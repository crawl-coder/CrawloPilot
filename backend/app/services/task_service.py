"""
任务创建与执行分发服务

手动运行（run_spider）与定时触发（调度器）共用：
- 校验爬虫/代码目录/节点
- 创建 TaskInstance（含 schedule_id / expected_run_at）
- 按节点 connect_type 分发到 local / ssh / docker / agent 执行器

P0 止血：
- 本地执行默认关闭（LOCAL_EXECUTOR_ENABLED），开启后仅管理员可用（S1）；
- 超时统一解析并下发到全部执行面（R9）；
- 分布式运行在 V3 重做，当前直接返回 501（R3）；
- 停止任务统一走 stop_task_instance：找不到句柄时不再无条件写 CANCELLED（R7）。
"""
import asyncio
import logging
import os

from typing import Dict, Optional
from app.core.time_utils import cn_now
from threading import Thread

from app.models import (
    TaskInstance,
    TaskStatus,
    Spider,
    SpiderStatus,
    Node,
    Server,
    ServerStatus,
    DeployMode,
)
from app.services.upload_service import UploadService

logger = logging.getLogger(__name__)

# 本地执行开关（P0 先读环境变量；合并时挪到 core/config.py 的 settings）
LOCAL_DISABLED_MESSAGE = "本地执行已关闭，请选择服务器 / 节点，或由管理员开启 LOCAL_EXECUTOR_ENABLED"
LOCAL_ADMIN_ONLY_MESSAGE = "本地执行仅管理员可用，请选择服务器 / 节点"
DISTRIBUTED_UNAVAILABLE_MESSAGE = "分布式运行在 V3 重做，当前不可用"

DEFAULT_TASK_TIMEOUT_SECONDS = 3600
# Agent 任务的超时经任务环境变量下发（Agent 协议 v1 之前的过渡做法）
AGENT_TIMEOUT_ENV = "CRAWLOPILOT_TASK_TIMEOUT"


class DistributedNotAvailable(Exception):
    """分布式运行暂不可用（路由层转 501）"""


class TaskStopError(Exception):
    """停止任务失败（带 HTTP 状态码，供路由层转换）"""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def local_executor_enabled() -> bool:
    return os.environ.get("LOCAL_EXECUTOR_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")


def _is_admin(user) -> bool:
    return bool(user) and any(getattr(r, "name", None) == "admin" for r in (getattr(user, "roles", None) or []))


def check_local_execution_allowed(actor) -> None:
    """不选节点（本地执行）前的校验：开关关闭或非管理员时抛 ValueError"""
    if not local_executor_enabled():
        raise ValueError(LOCAL_DISABLED_MESSAGE)
    if not _is_admin(actor):
        raise ValueError(LOCAL_ADMIN_ONLY_MESSAGE)


def _to_seconds(value) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def resolve_timeout(timeout=None, spider=None) -> Optional[int]:
    """解析任务超时（秒）。返回 None 表示不限。

    优先级：显式传入 → 爬虫配置 spider.config.timeout_seconds（表单"超时时间"，兼容 timeout 键）
    → 环境变量 DEFAULT_TASK_TIMEOUT_SECONDS（默认 3600）。任一层取到 0 表示不限。
    """
    value = _to_seconds(timeout)
    if value is None and spider is not None:
        cfg = spider.config if isinstance(getattr(spider, "config", None), dict) else {}
        value = _to_seconds(cfg.get("timeout_seconds"))
        if value is None:
            value = _to_seconds(cfg.get("timeout"))
    if value is None:
        value = _to_seconds(os.environ.get("DEFAULT_TASK_TIMEOUT_SECONDS", str(DEFAULT_TASK_TIMEOUT_SECONDS)))
        if value is None:
            value = DEFAULT_TASK_TIMEOUT_SECONDS
    return value if value > 0 else None


def _update_spider_run_stats(db, spider):
    """回写爬虫运行统计"""
    spider.run_count = (spider.run_count or 0) + 1
    spider.last_run_at = cn_now()
    spider.last_run_status = "running"
    db.commit()


def _fire_and_forget(executor_getter, config):
    """在无 Starlette BackgroundTasks 的上下文（调度器线程）中启动执行器"""
    def runner():
        try:
            asyncio.run(executor_getter().execute_task(config))
        except Exception as e:
            logger.error(f"后台执行任务失败 task={config.task_id}: {e}")

    Thread(target=runner, daemon=True, name=f"task-exec-{config.task_id}").start()


def create_and_run_task(
    db,
    spider_id: int,
    node_id: int = None,
    schedule_id: int = None,
    expected_run_at=None,
    background_tasks=None,
    memory_limit=None,
    cpu_limit=None,
    timeout=None,
    task_args: Optional[str] = None,
    task_env: Optional[Dict[str, str]] = None,
    distribution_mode: str = "standalone",
    shared_redis_url: Optional[str] = None,
    worker_count: int = 1,
    timeout_seconds=None,
    actor=None,
):
    """
    创建任务并按节点分发

    Args:
        db: 数据库会话
        spider_id: 爬虫 ID
        node_id: 目标节点 ID（None=本地执行）
        schedule_id: 来源调度（定时触发时传入）
        expected_run_at: 期望触发时间（调度幂等用）
        background_tasks: Starlette BackgroundTasks（API 场景），无则内部起线程
        timeout / timeout_seconds: 超时秒数（同义，未传时见 resolve_timeout；0 表示不限）
        actor: 发起人（User）。本地执行要求开关开启且发起人是管理员；
               调度触发时传调度创建人。

    Returns:
        任务信息 dict（message / task_id / mode / ...）
    """
    if distribution_mode and distribution_mode != "standalone":
        raise DistributedNotAvailable(DISTRIBUTED_UNAVAILABLE_MESSAGE)

    spider = db.query(Spider).filter(Spider.id == spider_id).first()
    if not spider:
        raise ValueError("爬虫不存在")
    if spider.status == SpiderStatus.DISABLED:
        raise ValueError("爬虫已禁用，无法运行")
    if not node_id:
        check_local_execution_allowed(actor)
    effective_timeout = resolve_timeout(
        timeout_seconds if timeout_seconds is not None else timeout, spider
    )

    # B2：爬虫级并发守卫（手动 + 调度 + run-now 统一入口）
    max_concurrent = spider.max_concurrent or 0  # 0=不限
    if max_concurrent > 0:
        active_count = (
            db.query(TaskInstance)
            .filter(
                TaskInstance.spider_id == spider_id,
                TaskInstance.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING]),
            )
            .count()
        )
        if active_count >= max_concurrent:
            raise ValueError(
                f"爬虫并发守卫：当前活跃任务 {active_count} ≥ 上限 {max_concurrent}，"
                f"请等待现有任务完成或调高 max_concurrent"
            )

    upload_service = UploadService()
    code_dir = upload_service.get_spider_code_dir(spider.project_id, spider.id)
    if not code_dir or not os.path.exists(code_dir):
        raise ValueError("爬虫代码目录不存在，请先上传代码或克隆Git仓库")

    node = None
    if node_id:
        node = db.query(Node).get(node_id)
        if not node:
            raise ValueError("节点不存在")
        if node.status.value != "online":
            raise ValueError(f"节点 {node.name} 状态为 {node.status.value}，不可用")
        # 服务器维护中禁止分配新任务
        if node.server_id:
            server = db.query(Server).filter(Server.id == node.server_id).first()
            if server and server.status == ServerStatus.MAINTENANCE:
                raise ValueError(f"服务器 {server.name} 处于维护模式，暂不能分配任务")

    # 按节点类型确定部署模式，供 executor_registry 分发 stop/status/logs
    deploy_mode = DeployMode.from_connect_type(node.connect_type if node else None)
    task = TaskInstance(
        spider_id=spider.id,
        spider_name=spider.spider_name or spider.name,
        schedule_id=schedule_id,
        expected_run_at=expected_run_at,
        status=TaskStatus.PENDING,
        node_id=node.id if node else None,
        deploy_mode=deploy_mode,
        memory_limit=memory_limit,
        cpu_limit=cpu_limit,
        stats=_build_task_stats(task_args, task_env, effective_timeout, node),
        distribution_mode="standalone",
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    spider_name = spider.spider_name or spider.name
    task_stats = task.stats or {}
    task_args = task_stats.get("args")
    task_env = task_stats.get("env") or {}
    if node:
        if node.connect_type == "ssh":
            result = _dispatch_ssh(
                spider, task, node, code_dir, spider_name, background_tasks,
                task_args=task_args, task_env=task_env, timeout=effective_timeout,
            )
        elif node.connect_type == "docker":
            result = _dispatch_docker(
                spider, task, node, code_dir, spider_name, background_tasks,
                memory_limit=memory_limit, cpu_limit=cpu_limit,
                task_args=task_args, task_env=task_env, timeout=effective_timeout,
            )
        elif node.connect_type == "agent":
            result = _dispatch_agent(spider, task, node, db)
        else:
            result = _dispatch_ssh(
                spider, task, node, code_dir, spider_name, background_tasks,
                task_args=task_args, task_env=task_env, timeout=effective_timeout,
            )
    else:
        result = _dispatch_local(spider, task, code_dir, spider_name, background_tasks,
                                 timeout=effective_timeout,
                                 memory_limit=memory_limit,
                                 cpu_limit=cpu_limit,
                                 task_args=task_args, task_env=task_env)

    _update_spider_run_stats(db, spider)
    result["timeout_seconds"] = effective_timeout
    return result


def _build_task_stats(task_args, task_env, timeout_seconds, node) -> dict:
    """任务的运行参数快照（stats JSON，不改表结构）"""
    env = dict(task_env) if task_env else {}
    if node is not None and node.connect_type == "agent":
        # Agent 端从任务环境变量读取超时（0 = 不限）
        env[AGENT_TIMEOUT_ENV] = str(timeout_seconds or 0)
    return {"args": task_args, "env": env or None, "timeout_seconds": timeout_seconds}


def create_distributed_task(*args, **kwargs) -> dict:
    """模式 C（多节点共享队列）在 V3 重做，当前不可用。"""
    raise DistributedNotAvailable(DISTRIBUTED_UNAVAILABLE_MESSAGE)


def _dispatch_local(spider, task, code_dir, spider_name, background_tasks, timeout=None,
                    memory_limit=None, cpu_limit=None, task_args=None, task_env=None):
    """本地模式：子进程运行"""
    from app.services.local_executor import get_local_executor, LocalTaskConfig

    config = LocalTaskConfig(
        task_id=str(task.id),
        spider_id=str(spider.id),
        spider_name=spider_name,
        code_dir=code_dir,
        entry_file=spider.entry_file,
        spider_name_to_run=spider_name,
        timeout=timeout,
        memory_limit=memory_limit,
        cpu_limit=cpu_limit,
        extra_env=task_env or {},
        args=task_args,
    )
    if background_tasks:
        background_tasks.add_task(get_local_executor().execute_task, config)
    else:
        _fire_and_forget(get_local_executor, config)

    return {
        "message": "爬虫已启动(本地模式)",
        "task_id": task.id,
        "spider_id": spider.id,
        "mode": "local",
        "code_dir": code_dir,
        "entry_file": spider.entry_file,
    }


def _dispatch_ssh(spider, task, node, code_dir, spider_name, background_tasks,
                  task_args=None, task_env=None, timeout=None):
    """SSH 模式：上传代码远程运行"""
    from app.services.ssh_executor import get_ssh_executor, SshTaskConfig
    from app.core.crypto import decrypt_or_plain

    config = SshTaskConfig(
        task_id=str(task.id),
        spider_id=str(spider.id),
        spider_name=spider_name,
        ssh_host=node.ssh_host or node.host,
        ssh_port=node.ssh_port or 22,
        ssh_user=node.ssh_user or "root",
        ssh_pwd=decrypt_or_plain(node.ssh_pwd),
        ssh_key=decrypt_or_plain(node.ssh_key),
        code_dir=code_dir,
        entry_file=spider.entry_file,
        spider_name_to_run=spider_name,
        extra_env=task_env or {},
        args=task_args,
        timeout=timeout,
    )
    if background_tasks:
        background_tasks.add_task(get_ssh_executor().execute_task, config)
    else:
        _fire_and_forget(get_ssh_executor, config)

    return {
        "message": "爬虫运行指令已发送(SSH模式)",
        "task_id": task.id,
        "spider_id": spider.id,
        "mode": "ssh",
        "node_id": node.id,
        "node_name": node.name,
        "host": node.ssh_host or node.host,
        "workspace": f"/opt/crawlopilot/workspace/{task.id}/",
    }


def _dispatch_docker(spider, task, node, code_dir, spider_name, background_tasks,
                     memory_limit=None, cpu_limit=None, task_args=None, task_env=None,
                     timeout=None):
    """Docker 模式：直连节点 Docker API"""
    from app.services.docker_executor import get_docker_executor, DockerTaskConfig

    config = DockerTaskConfig(
        task_id=str(task.id),
        spider_id=str(spider.id),
        spider_name=spider_name,
        project_id=spider.project_id,
        code_dir=code_dir,
        entry_file=spider.entry_file,
        spider_name_to_run=spider_name,
        node_host=node.host,
        node_port=node.port or 2375,
        docker_host=node.docker_host,
        memory_limit=memory_limit or "512m",
        cpu_limit=cpu_limit or 1.0,
        args=task_args,
        env=task_env or {},
        timeout=timeout,
    )
    if background_tasks:
        background_tasks.add_task(get_docker_executor().execute_task, config)
    else:
        _fire_and_forget(get_docker_executor, config)

    return {
        "message": "爬虫运行指令已发送(Docker直连模式)",
        "task_id": task.id,
        "spider_id": spider.id,
        "mode": "docker",
        "node_id": node.id,
        "node_name": node.name,
        "docker_host": f"{node.host}:{node.port or 2375}",
    }


def _dispatch_agent(spider, task, node, db):
    """Agent 模式：任务保持 PENDING，由节点 agent 领取执行"""
    task.deploy_mode = DeployMode.AGENT
    task.node_id = node.id
    db.commit()

    return {
        "message": "任务已派发给节点 Agent",
        "task_id": task.id,
        "spider_id": spider.id,
        "mode": "agent",
        "node_id": node.id,
        "node_name": node.name,
    }


# ==================== 停止（R7 止血） ====================

STOPPABLE_STATUSES = (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED)
NOT_MANAGED_MESSAGE = (
    "任务不在本实例管理中（找不到进程 / 容器句柄，可能控制面已重启或任务由其他实例启动），"
    "任务状态未修改"
)


def _mode_value(task) -> str:
    dm = getattr(task, "deploy_mode", None)
    if dm is None:
        return "local"
    return dm.value if hasattr(dm, "value") else str(dm)


async def stop_task_instance(db, task) -> dict:
    """停止任务（路由层 / WebSocket 共用）。

    - 能找到执行器句柄 → 停止，由执行器回写 CANCELLED；
    - Agent 模式：排队中（PENDING）直接原子改为 CANCELLED（之后不会再被领取）；
      已领取的写停止标记，由 Agent 终止进程后回报；
    - 其他情况（找不到句柄）→ 抛 TaskStopError(409)，**不修改任务状态**。
    """
    from sqlalchemy import update
    from app.services.executor_registry import get_executor_for_task
    from app.core.time_utils import cn_now as _now

    status = task.status if isinstance(task.status, TaskStatus) else TaskStatus(task.status)
    if status not in STOPPABLE_STATUSES:
        raise TaskStopError(f"任务状态为 {status.value}，无法停止", status_code=400)

    task_id = str(task.id)
    if _mode_value(task) == "agent":
        if status == TaskStatus.PENDING:
            res = db.execute(
                update(TaskInstance)
                .where(TaskInstance.id == task.id, TaskInstance.status == TaskStatus.PENDING)
                .values(status=TaskStatus.CANCELLED, finished_at=_now(),
                        error_message="排队中被停止（未被 Agent 领取）")
            )
            db.commit()
            if res.rowcount:
                return {"message": "任务已取消（尚未被 Agent 领取）", "task_id": task_id, "status": "cancelled"}
            db.refresh(task)
        ok = await get_executor_for_task(task).stop_task(task_id)
        if not ok:
            raise TaskStopError("写入 Agent 停止标记失败", status_code=500)
        return {"message": "已向 Agent 发送停止指令，等待其终止进程后回报", "task_id": task_id,
                "status": "stopping"}

    ok = await get_executor_for_task(task).stop_task(task_id)
    if not ok:
        raise TaskStopError(NOT_MANAGED_MESSAGE, status_code=409)
    return {"message": "任务已停止", "task_id": task_id, "status": "cancelled"}

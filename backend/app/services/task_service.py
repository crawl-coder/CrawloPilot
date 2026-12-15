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

V3 P1：
- 状态写入统一经 run_state.transition（条件 UPDATE + event_outbox）；
- 派发前把当前代码目录打包成 code_revision 并钉住（相同内容复用），本地 / SSH / Docker 从代码包解出的
  任务工作目录运行，Agent 按版本下载同一个代码包；
- 运行参数从 stats 迁到独立列（legacy_args / env / timeout_seconds），来源字段（trigger / attempt / ...）；
- 爬虫级并发守卫：同一事务内锁爬虫行后计数（MySQL `SELECT ... FOR UPDATE`；SQLite 退化为进程内串行），
  心跳超期的任务不计入。
"""
import asyncio
import logging
import os
import threading

from typing import Dict, Optional
from app.core.time_utils import cn_now
from threading import Thread

from app.models import (
    Project,
    RunWorker,
    TaskInstance,
    TaskStatus,
    Spider,
    SpiderStatus,
    Node,
    Server,
    ServerStatus,
    DeployMode,
)
from app.services import run_state
from app.services.code_dir import existing_spider_code_dir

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


def has_platform_perm(user, perm: str) -> bool:
    """平台级权限码（V3 P5：不再直接判 is_superuser）。Principal 与 User 都适用；
    限定团队的 API Token 不带平台权限，作用域不含该码的 token 也没有。"""
    if not user:
        return False
    from app.core.permissions import as_principal
    return as_principal(user).has(perm)


def _is_admin(user) -> bool:
    """本地执行 / 本机服务器的使用权：platform:system（平台管理员默认拥有）"""
    from app.core.permissions import Perm
    return has_platform_perm(user, Perm.PLATFORM_SYSTEM)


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

    优先级：显式传入 → 爬虫 ``spider.timeout_seconds``（V3 P3 新列，旧 config 只读兼容
    ``spider.config.timeout_seconds`` / ``timeout``）→ 环境变量 DEFAULT_TASK_TIMEOUT_SECONDS（默认 3600）。
    任一层取到 0 表示不限。
    """
    value = _to_seconds(timeout)
    if value is None and spider is not None:
        value = _to_seconds(getattr(spider, "timeout_seconds", None))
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
    """回写爬虫"上次运行"字段（run_count 累加列已停止写入，接口从运行表聚合：services/run_counts.py）"""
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
    *,
    trigger: Optional[str] = None,
    scheduled_for=None,
    retry_of_run_id: Optional[int] = None,
    attempt: int = 1,
    revision_id: Optional[int] = None,
):
    """
    创建任务并按节点分发

    Args:
        db: 数据库会话
        spider_id: 爬虫 ID
        node_id: 目标节点 ID（None=本地执行）
        schedule_id: 来源调度（定时触发时传入）
        expected_run_at / scheduled_for: 计划触发时间（同义，调度幂等用）
        background_tasks: Starlette BackgroundTasks（API 场景），无则内部起线程
        timeout / timeout_seconds: 超时秒数（同义，未传时见 resolve_timeout；0 表示不限）
        actor: 发起人（User）。本地执行要求开关开启且发起人是管理员；
               调度触发时传调度创建人。
        trigger: manual / schedule / api / retry / resume（默认：有 schedule_id 为 schedule，否则 manual）
        retry_of_run_id / attempt: 重试来源与第几次尝试
        revision_id: 指定代码版本（重试沿用原任务的版本）；不传时把当前代码目录打包成版本

    Returns:
        任务信息 dict（message / task_id / mode / revision_id / ...）
    """
    from app.services import code_revision as revisions
    from app.services.run_service import resolve_run_revision

    scheduled_for = scheduled_for if scheduled_for is not None else expected_run_at
    if distribution_mode and distribution_mode != "standalone":
        raise DistributedNotAvailable(DISTRIBUTED_UNAVAILABLE_MESSAGE)

    spider = db.query(Spider).filter(Spider.id == spider_id).first()
    if not spider:
        raise ValueError("爬虫不存在")
    if spider.status == SpiderStatus.DISABLED:
        raise ValueError("爬虫已禁用，无法运行")
    if not getattr(spider, "enabled", True) or getattr(spider, "missing", False):
        raise ValueError("爬虫已禁用或在当前版本中已不存在，无法运行")
    if not node_id:
        check_local_execution_allowed(actor)
    effective_timeout = resolve_timeout(
        timeout_seconds if timeout_seconds is not None else timeout, spider
    )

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
            if server and (server.admin_state or "active") != "active":
                raise ValueError(f"服务器 {server.name} 当前为 {server.admin_state}，暂不能分配任务")

    # 代码版本：项目当前版本优先（V3 P3）；没有当前版本时回退按爬虫目录打包（P1/P2 兼容）
    project = db.query(Project).filter(Project.id == spider.project_id).first()
    rev = resolve_run_revision(
        db, spider, project, revision_id=revision_id, use_latest_code=(revision_id is None),
        created_by=getattr(actor, "id", None),
    )

    # 按节点类型确定部署模式，供 executor_registry 分发 stop/status/logs
    deploy_mode = DeployMode.from_connect_type(node.connect_type if node else None)
    now = cn_now()
    task = TaskInstance(
        team_id=project.team_id if project else None,
        project_id=spider.project_id,
        spider_id=spider.id,
        spider_name=spider.name,
        schedule_id=schedule_id,
        trigger=trigger or ("schedule" if schedule_id else "manual"),
        triggered_by=getattr(actor, "id", None),
        scheduled_for=scheduled_for,
        expected_run_at=scheduled_for,  # 旧列双写一个版本
        retry_of_run_id=retry_of_run_id,
        attempt=attempt or 1,
        revision_id=rev.id,
        status=TaskStatus.PENDING,
        desired_state="run",
        queued_at=now,
        created_at=now,
        node_id=node.id if node else None,
        deploy_mode=deploy_mode,
        memory_limit=memory_limit,
        cpu_limit=cpu_limit,
        env=dict(task_env) if task_env else None,
        legacy_args=task_args or None,
        timeout_seconds=effective_timeout or 0,
        distribution_mode="standalone",
    )
    _guarded_insert(db, spider, task)
    db.add(RunWorker(run_id=task.id, server_id=task.node_id, worker_id="w0", status=TaskStatus.PENDING.value,
                     log_path=f"_task_logs/task_{task.id}.log"))
    db.commit()
    db.refresh(task)

    spider_name = spider.name
    task_args = task.legacy_args
    task_env = dict(task.env or {})
    code_dir = None
    if not (node and node.connect_type == "agent"):
        # 推送式执行器：从代码包解出到任务工作目录运行（派发之后再改代码目录不影响本任务）
        try:
            code_dir = revisions.prepare_run_workdir(task.id, rev)
        except Exception as e:
            run_state.finish_run(db, task.id, {TaskStatus.PENDING}, TaskStatus.FAILED,
                                 error_message=f"准备任务工作目录失败: {e}", failure_class="env_error")
            raise ValueError(f"准备任务工作目录失败: {e}")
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
    result["revision_id"] = rev.id
    result["code_digest"] = rev.digest
    return result


# 爬虫级并发守卫的进程内互斥（SQLite 没有行锁，退化为串行；MySQL 另加 SELECT ... FOR UPDATE）
_GUARD_LOCK = threading.Lock()


def _guarded_insert(db, spider, task):
    """B2 爬虫级并发守卫（手动 + 调度 + run-now + 重试统一入口）与插入在同一事务内完成。

    - MySQL：先 `SELECT ... FROM spider WHERE id=? FOR UPDATE` 锁住爬虫行，同一爬虫的并发派发串行化；
    - 计数排除心跳超期的任务（RUNNING / PAUSED / STOPPING 且最近心跳早于 RUN_HEARTBEAT_TIMEOUT_SECONDS），
      僵尸不再占用并发名额；
    - 超限时回滚并抛 ValueError（调用方转 400 / 调度记 skipped_overlap）。
    """
    max_concurrent = spider.max_concurrent or 0  # 0=不限
    with _GUARD_LOCK:
        try:
            if max_concurrent > 0:
                # 先结束当前事务：InnoDB 可重复读的快照在事务内第一次普通读时建立，
                # 必须让新事务从"锁爬虫行"开始，之后的计数才能看到并发派发已提交的任务
                db.commit()
                db.query(Spider.id).filter(Spider.id == spider.id).with_for_update().first()
                active_count = (
                    db.query(TaskInstance)
                    .filter(TaskInstance.spider_id == spider.id, run_state.counted_active_filter())
                    .count()
                )
                if active_count >= max_concurrent:
                    raise ValueError(
                        f"爬虫并发守卫：当前活跃任务 {active_count} ≥ 上限 {max_concurrent}，"
                        f"请等待现有任务完成或调高 max_concurrent"
                    )
            db.add(task)
            db.flush()
            db.commit()
        except Exception:
            db.rollback()
            raise


def agent_task_env(task) -> Dict[str, str]:
    """下发给 Agent 的环境变量：用户环境变量 + 超时（Agent 协议 v1 之前经环境变量下发，0 = 不限）"""
    env = dict(task.env or {})
    env[AGENT_TIMEOUT_ENV] = str(task.timeout_seconds or 0)
    return env


def retry_run(db, task, actor=None, use_latest_code: bool = False, background_tasks=None) -> dict:
    """重试（手动）：trigger=retry、retry_of_run_id、attempt+1，沿用原任务的代码版本、节点、参数、
    schedule_id / scheduled_for；use_latest_code=True 时把当前代码目录重新打包。

    同一调度槽位（schedule_id, scheduled_for）多次重试时 attempt 取该槽位已有最大值 + 1，避免撞唯一约束。
    """
    from sqlalchemy import func

    status = task.status if isinstance(task.status, TaskStatus) else TaskStatus(task.status)
    if status not in run_state.TERMINAL_STATUSES:
        raise ValueError("运行中的任务不能重试，请先停止")
    if not task.spider_id:
        raise ValueError("任务关联的爬虫已删除，无法重试")

    attempt = (task.attempt or 1) + 1
    if task.schedule_id and task.scheduled_for:
        top = (db.query(func.max(TaskInstance.attempt))
               .filter(TaskInstance.schedule_id == task.schedule_id,
                       TaskInstance.scheduled_for == task.scheduled_for).scalar()) or 0
        attempt = max(attempt, top + 1)

    # 参数：新列优先；P1 之前创建、未经迁移回填的行退回 stats
    prev = task.stats if isinstance(task.stats, dict) else {}
    args = task.legacy_args if task.legacy_args is not None else prev.get("args")
    env = dict(task.env or prev.get("env") or {})
    env.pop(AGENT_TIMEOUT_ENV, None)  # 由派发时按新任务重新注入
    if task.timeout_seconds is not None:
        timeout = task.timeout_seconds  # 0 = 不限
    elif "timeout_seconds" in prev:
        timeout = prev["timeout_seconds"] if prev["timeout_seconds"] is not None else 0
    else:
        timeout = None  # 未记录：按爬虫配置 / 全局默认重新解析

    # V3 P2：经统一创建入口（run_service）——v1 运行沿用目标（服务器 / 标签 / 任意）与结构化参数，
    # 旧运行沿用 node_id（LEGACY_EXECUTORS 关闭时拒绝）
    from app.services import run_service
    return run_service.create_run(
        db,
        spider_id=task.spider_id,
        target=run_service.run_target_of(task),
        schedule_id=task.schedule_id,
        scheduled_for=task.scheduled_for,
        background_tasks=background_tasks,
        memory_limit=task.memory_limit,
        cpu_limit=task.cpu_limit,
        settings=task.settings if isinstance(task.settings, dict) else None,
        spider_args=task.spider_args if isinstance(task.spider_args, dict) else None,
        legacy_args=args,
        env=env or None,
        timeout_seconds=timeout,
        actor=actor,
        trigger="retry",
        retry_of_run_id=task.id,
        attempt=attempt,
        revision_id=None if use_latest_code else task.revision_id,
        mode=(task.distribution_mode or "standalone"),
        worker_count=task.worker_count or 1,
        cluster_connection_id=task.cluster_connection_id,
        project_name=task.project_name,
    )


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
    """Agent 模式：任务保持 PENDING（QUEUED），由节点 agent 领取执行"""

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


def _executor_has_handle(executor, task_id: str) -> bool:
    """执行器是否持有任务句柄。没有 has_task 的执行器（SSH：可凭节点凭据兜底清理）视为有。"""
    has_task = getattr(executor, "has_task", None)
    return bool(has_task(task_id)) if callable(has_task) else True


async def stop_task_instance(db, task, keep_checkpoint: bool = False) -> dict:
    """停止任务（路由层 / WebSocket 共用）。用户操作只改 desired_state，状态转换经 run_state。

    - 排队中 / 准备中（PENDING）：控制面直接 PENDING → CANCELLED（之后不会再被领取；
      推送式执行器启动进程后发现任务已不在活跃状态会立即终止进程）；
    - Agent 模式运行中：RUNNING / PAUSED → STOPPING（desired_state=stop），Agent 轮询到后终止进程并回报 CANCELLED；
    - 本地 / SSH / Docker 运行中：找得到句柄 → 先转 STOPPING，再由执行器停止并回写 CANCELLED；
      找不到句柄 → 抛 TaskStopError(409)，**不修改任务状态**（P0 语义）；
    - STOPPING 宽限期内执行器没有确认的，由 reaper 判 CANCELLED 或 LOST。
    """
    from app.services.executor_registry import get_executor_for_task

    status = task.status if isinstance(task.status, TaskStatus) else TaskStatus(task.status)
    if status == TaskStatus.STOPPING:
        raise TaskStopError("任务正在停止中，请稍候", status_code=409)
    if status not in STOPPABLE_STATUSES:
        raise TaskStopError(f"任务状态为 {status.value}，无法停止", status_code=400)

    task_id = str(task.id)
    agent = _mode_value(task) == "agent"
    if keep_checkpoint:
        if status == TaskStatus.PENDING:
            raise TaskStopError("任务尚未开始运行，无法保留断点（请直接停止）", status_code=400)
        if not agent:
            raise TaskStopError("只有 Agent v1 运行支持停止并保留断点", status_code=400)
        if (getattr(task, "distribution_mode", None) or "standalone") == "distributed":
            raise TaskStopError("分布式运行不支持停止并保留断点", status_code=400)
        spider = db.query(Spider).filter(Spider.id == task.spider_id).first() if task.spider_id else None
        if spider is None or not getattr(spider, "checkpoint_enabled", False):
            raise TaskStopError("爬虫未开启断点续爬，无法停止并保留断点", status_code=400)
    if status == TaskStatus.PENDING:
        reason = "排队中被停止（未被 Agent 领取）" if agent else "排队 / 准备中被停止（进程尚未启动）"
        if run_state.finish_run(db, task.id, {TaskStatus.PENDING}, TaskStatus.CANCELLED,
                                desired_state="stop", error_message=reason, finish_reason="cancelled_in_queue"):
            message = "任务已取消（尚未被 Agent 领取）" if agent else "任务已取消（尚未开始运行）"
            return {"message": message, "task_id": task_id, "status": "cancelled"}
        db.refresh(task)
        status = TaskStatus(task.status)
        if status not in (TaskStatus.RUNNING, TaskStatus.PAUSED):
            raise TaskStopError(f"任务状态为 {status.value}，无法停止", status_code=409)

    if agent:
        transition_fields = {"desired_state": "stop_checkpoint"} if keep_checkpoint else {}
        if not run_state.transition(db, task.id, {TaskStatus.RUNNING, TaskStatus.PAUSED}, TaskStatus.STOPPING,
                                    **transition_fields):
            db.refresh(task)
            raise TaskStopError(f"任务状态为 {TaskStatus(task.status).value}，无法停止", status_code=409)
        result = {"message": ("已向 Agent 发送停止并保留断点指令（SIGINT 优雅关闭），等待其保存检查点后回报"
                               if keep_checkpoint else "已向 Agent 发送停止指令，等待其终止进程后回报"),
                  "task_id": task_id, "status": "stopping"}
        if keep_checkpoint:
            result["keep_checkpoint"] = True
        return result

    executor = get_executor_for_task(task)
    if not _executor_has_handle(executor, task_id):
        raise TaskStopError(NOT_MANAGED_MESSAGE, status_code=409)
    if not run_state.transition(db, task.id, {TaskStatus.RUNNING, TaskStatus.PAUSED}, TaskStatus.STOPPING):
        db.refresh(task)
        raise TaskStopError(f"任务状态为 {TaskStatus(task.status).value}，无法停止", status_code=409)
    ok = await executor.stop_task(task_id)
    if not ok:
        raise TaskStopError("停止指令执行失败：任务已进入 STOPPING，宽限期后由回收器判定", status_code=500)
    return {"message": "任务已停止", "task_id": task_id, "status": "cancelled"}

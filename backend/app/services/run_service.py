"""
统一运行创建入口（V3 计划 6.3：`POST /runs`；4.3 的 run.target；5.5 延迟绑定）

所有创建运行的地方都经 ``create_run``：
- ``POST /api/v1/runs``（新入口）；
- ``POST /spiders/{id}/run``、``POST /execution/tasks``（旧入口，保留一个版本作别名）；
- 调度触发（``schedule_engine.tick`` / ``fire_direct``）与手动重试（``task_service.retry_run``）。

目标（target）：

| 写法 | 去向 |
|---|---|
| ``{"server_id": n}`` | 写 ``server_id``、``deploy_mode=agent``，进入 QUEUED 等该服务器的 Agent v1 领取（**不派发旧执行器**） |
| ``{"labels": {"k": "v"}}`` | ``server_id`` 留空，``target`` 存 JSON；标签全部匹配的 v1 服务器可领取（agent_v1.target_matches） |
| ``{"any": true}`` | ``server_id`` 留空；任意团队可见、在线、有空槽的 v1 服务器可领取 |
| ``{"node_id": n}`` / 旧字段 ``node_id`` | 旧执行器（SSH / Docker / 旧 Agent 节点），走 ``task_service.create_and_run_task``；``LEGACY_EXECUTORS=false`` 时拒绝 |
| 都不给（只有旧入口） | "本地"：``LOCAL_EXECUTOR_ENABLED`` 且管理员；``LOCAL_EXECUTION_MODE=agent``（默认）且有在线的本机服务器（``server.is_local``）时改为该服务器的 v1 运行，否则旧本地执行器（响应带 ``hint`` 建议部署本机 Agent） |

本机服务器（``is_local``）只有平台管理员能作为目标（显式 ``server_id`` 也一样），且不参与标签 / 任意目标的匹配
（agent_v1.candidate_filter）：它跑在控制面所在机器上，等同于本地执行器。

权限：调用方先做 ``task:run``（get_spider_for_user）；这里校验目标服务器的团队可见性：
``server.team_id`` 为空（全平台共享）或等于爬虫所属团队，否则按"服务器不存在"处理（404，不泄露存在性）。
"""
from __future__ import annotations

import logging
import re
import shlex
from typing import Any, Optional

from app.core.config import settings as app_settings
from app.core.time_utils import cn_now
from app.models import (
    ClusterConnection, DeployMode, Project, ProjectStatus, RunWorker, Server, Spider, SpiderStatus, TaskInstance,
    TaskStatus,
)
from app.services.cluster_service import (
    CLUSTER_REDIS_REF_PREFIX, default_project_name, validate_project_name,
)
from app.services.crawlo_command import setting_value

S = TaskStatus
logger = logging.getLogger(__name__)

LEGACY_DISABLED_MESSAGE = "旧执行器已关闭，请为该服务器安装 Agent v1，或设 LEGACY_EXECUTORS=true（3.1 移除）"
LOCAL_AGENT_HINT = ("本地运行使用旧的本地执行器（在平台进程内运行爬虫），建议部署本机 Agent："
                    "docker compose --profile local-agent up -d，或 ./start-dev.sh --with-local-agent")
LOCAL_SERVER_ADMIN_ONLY_MESSAGE = "本机服务器仅平台管理员可用，请选择其他服务器"
LOCAL_SPLIT_LEGACY_MESSAGE = ("调度进程（PROCESS_ROLE=scheduler）不能使用旧本地执行器运行（停止 / 日志依赖 api 进程），"
                              "请部署本机 Agent 或为调度选择服务器")
_SETTING_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_ARG_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,127}$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.:/\-]{1,64}$")
_MEMORY_RE = re.compile(r"^\d+(\.\d+)?[kKmMgG]?$")
MAX_ITEMS = 100
MAX_VALUE_LEN = 4096


class RunCreateError(ValueError):
    """创建运行失败（带 HTTP 状态码，路由层转换）"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def legacy_executors_enabled() -> bool:
    return bool(app_settings.LEGACY_EXECUTORS)


def legacy_disabled_message(db=None, node_id: Any = None) -> str:
    """旧执行器关闭时的提示：能找到旧节点所在服务器时点名该服务器"""
    if db is not None and node_id:
        from app.models import Node
        try:
            node = db.get(Node, int(node_id))
        except (TypeError, ValueError):
            node = None
        server = db.get(Server, node.server_id) if node is not None and node.server_id else None
        if server is not None:
            return (f"旧执行器已关闭，请为服务器 {server.name} 安装 Agent v1 并改用服务器目标，"
                    f"或设 LEGACY_EXECUTORS=true（3.1 移除）")
    return LEGACY_DISABLED_MESSAGE


def local_execution_mode() -> str:
    mode = (app_settings.LOCAL_EXECUTION_MODE or "agent").strip().lower()
    return mode if mode in ("agent", "legacy") else "agent"


def find_local_agent_server(db) -> Optional[Server]:
    """在线、可接单的本机服务器（server.is_local）。心跳超过 AGENT_OFFLINE_AFTER_SECONDS 的视为离线
    （不等 reaper 把 agent_state 改成 offline）。"""
    from datetime import timedelta

    q = db.query(Server).filter(Server.is_local.is_(True), Server.agent_state == "online",
                                Server.admin_state == "active", Server.token_hash.isnot(None))
    offline_after = app_settings.AGENT_OFFLINE_AFTER_SECONDS
    if offline_after and offline_after > 0:
        q = q.filter(Server.last_heartbeat_at >= cn_now() - timedelta(seconds=offline_after))
    return q.order_by(Server.id).first()


# ==================== 校验 ====================

def normalize_target(target: Any = None, node_id: Any = None) -> Optional[dict]:
    """规范化目标。返回 {"server_id": n} | {"labels": {...}} | {"any": True} | {"node_id": n} | None（本地）。

    非法时抛 RunCreateError(422)。``target`` 与旧字段 ``node_id`` 同时给出时以 target 为准。"""
    if target in (None, {}, ""):
        if node_id in (None, "", 0, "0"):
            return None
        target = {"node_id": node_id}
    if not isinstance(target, dict):
        raise RunCreateError("target 必须是对象：{\"server_id\": n} / {\"labels\": {...}} / {\"any\": true}", 422)
    keys = {k for k, v in target.items() if v not in (None, False, {}, "")}
    if len(keys) != 1:
        raise RunCreateError("target 只能给出 server_id、labels、any、node_id 中的一个", 422)
    kind = keys.pop()
    value = target[kind]
    if kind in ("server_id", "node_id"):
        try:
            ident = int(value)
        except (TypeError, ValueError):
            raise RunCreateError(f"target.{kind} 必须是整数", 422)
        if ident <= 0:
            raise RunCreateError(f"target.{kind} 必须是正整数", 422)
        return {kind: ident}
    if kind == "labels":
        if not isinstance(value, dict) or not value:
            raise RunCreateError("target.labels 必须是非空对象", 422)
        if len(value) > 20:
            raise RunCreateError("target.labels 最多 20 个", 422)
        labels = {}
        for k, v in value.items():
            k, v = str(k), str(v)
            if not _LABEL_RE.match(k) or len(v) > 128:
                raise RunCreateError(f"标签不合法：{k}", 422)
            labels[k] = v
        return {"labels": labels}
    if kind == "any":
        if value is not True:
            raise RunCreateError("target.any 只能为 true", 422)
        return {"any": True}
    raise RunCreateError(f"未知的目标类型：{kind}", 422)


def _check_mapping(name: str, data: Optional[dict], key_re: re.Pattern, scalar_only: bool = False) -> Optional[dict]:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise RunCreateError(f"{name} 必须是对象", 422)
    if len(data) > MAX_ITEMS:
        raise RunCreateError(f"{name} 最多 {MAX_ITEMS} 项", 422)
    out = {}
    for k, v in data.items():
        k = str(k)
        if not key_re.match(k):
            raise RunCreateError(f"{name} 的键不合法：{k!r}", 422)
        if v is None:
            # V3 P3：None 表示删除该 key（墓碑），保留到分层合并阶段处理
            out[k] = None
            continue
        if scalar_only and isinstance(v, (dict, list)):
            raise RunCreateError(f"{name}.{k} 必须是字符串", 422)
        if len(setting_value(v)) > MAX_VALUE_LEN:
            raise RunCreateError(f"{name}.{k} 的值过长（上限 {MAX_VALUE_LEN} 字符）", 422)
        out[k] = str(v) if scalar_only else v
    return out or None


def check_params(settings: Optional[dict], spider_args: Optional[dict], env: Optional[dict]):
    return (
        _check_mapping("settings", settings, _SETTING_KEY_RE),
        _check_mapping("spider_args", spider_args, _ARG_KEY_RE),
        _check_mapping("env", env, _ENV_KEY_RE, scalar_only=True),
    )


def check_resources(resources: Optional[dict]) -> tuple:
    """resources={"memory": "512m", "cpus": 1.5} → (memory_limit, cpu_limit)"""
    if not resources:
        return None, None
    if not isinstance(resources, dict):
        raise RunCreateError("resources 必须是对象", 422)
    unknown = set(resources) - {"memory", "cpus"}
    if unknown:
        raise RunCreateError(f"resources 不支持：{', '.join(sorted(unknown))}", 422)
    memory = resources.get("memory")
    if memory not in (None, ""):
        memory = str(memory).strip()
        if not _MEMORY_RE.match(memory):
            raise RunCreateError("resources.memory 格式如 512m / 1g", 422)
    else:
        memory = None
    cpus = resources.get("cpus")
    if cpus not in (None, ""):
        try:
            cpus = float(cpus)
        except (TypeError, ValueError):
            raise RunCreateError("resources.cpus 必须是数字", 422)
        if cpus <= 0 or cpus > 256:
            raise RunCreateError("resources.cpus 超出范围", 422)
    else:
        cpus = None
    return memory, cpus


def legacy_args_from(settings: Optional[dict], spider_args: Optional[dict], extra: Optional[str] = None) -> Optional[str]:
    """旧执行器只认整串参数：结构化 settings / spider_args 转成 ``-s K=V`` / ``-a k=v``（shell 安全引用）"""
    parts = []
    for k, v in (settings or {}).items():
        parts += ["-s", f"{k}={setting_value(v)}"]
    for k, v in (spider_args or {}).items():
        parts += ["-a", f"{k}={setting_value(v)}"]
    text = " ".join(shlex.quote(p) for p in parts)
    if extra:
        text = f"{text} {extra}".strip()
    return text or None


def server_visible_to_team(server: Optional[Server], team_id: Optional[int]) -> bool:
    if server is None:
        return False
    return server.team_id is None or (team_id is not None and int(server.team_id) == int(team_id))


def _resolve_server(db, server_id: int, team_id: Optional[int]) -> Server:
    server = db.get(Server, int(server_id))
    if not server_visible_to_team(server, team_id):
        raise RunCreateError("服务器不存在", 404)
    state = server.admin_state or "active"
    if state != "active":
        raise RunCreateError(f"服务器 {server.name} 当前为 {state}，不接受新任务", 409)
    return server


# ==================== 创建 ====================

PROJECT_DELETED_MESSAGE = "爬虫所属项目已删除，不能创建运行"


def ensure_project_not_deleted(db, spider_id) -> None:
    """已删除项目（及其下爬虫）不能再创建运行（手动 / 调度 / 重试 / 断点续爬统一在这里拒绝）。"""
    try:
        sid = int(spider_id)
    except (TypeError, ValueError):
        return
    row = (db.query(Project.status)
           .join(Spider, Spider.project_id == Project.id)
           .filter(Spider.id == sid).first())
    if row is not None and getattr(row[0], "value", row[0]) == ProjectStatus.DELETED.value:
        raise RunCreateError(PROJECT_DELETED_MESSAGE, 404)


def create_run(
    db,
    *,
    spider_id: int,
    target: Any = None,
    node_id: Any = None,
    settings: Optional[dict] = None,
    spider_args: Optional[dict] = None,
    env: Optional[dict] = None,
    legacy_args: Optional[str] = None,
    timeout_seconds: Optional[int] = None,
    resources: Optional[dict] = None,
    memory_limit: Optional[str] = None,
    cpu_limit: Optional[float] = None,
    use_latest_code: bool = True,
    revision_id: Optional[int] = None,
    actor=None,
    trigger: Optional[str] = None,
    schedule_id: Optional[int] = None,
    scheduled_for=None,
    retry_of_run_id: Optional[int] = None,
    attempt: int = 1,
    background_tasks=None,
    allow_local: bool = True,
    mode: Optional[str] = None,
    worker_count: Optional[int] = None,
    cluster_connection_id: Optional[int] = None,
    project_name: Optional[str] = None,
    resume_from_run_id: Optional[int] = None,
    checkpoint_dir: Optional[str] = None,
) -> dict:
    """创建一次运行。返回 dict（含 task_id / run_id / mode / ...，与旧 create_and_run_task 的返回兼容）。

    - use_latest_code=True（默认）：把当前代码目录打包成版本（相同内容复用）；
      False：沿用该爬虫最近一个可用版本（没有则报错）。revision_id 显式给出时优先。
    - 失败抛 RunCreateError（带状态码）或 ValueError（400）。"""
    from app.services import task_service

    ensure_project_not_deleted(db, spider_id)
    tgt = normalize_target(target, node_id)
    settings, spider_args, env = check_params(settings, spider_args, env)
    from app.services.run_params import merge_run_params
    settings, spider_args, env = merge_run_params(
        db, spider_id=spider_id, schedule_id=schedule_id,
        settings=settings, spider_args=spider_args, env=env)
    mem, cpus = check_resources(resources)
    memory_limit = mem or memory_limit
    cpu_limit = cpus if cpus is not None else cpu_limit
    if timeout_seconds is not None:
        try:
            timeout_seconds = int(timeout_seconds)
        except (TypeError, ValueError):
            raise RunCreateError("timeout_seconds 必须是整数", 422)
        if timeout_seconds < 0:
            raise RunCreateError("timeout_seconds 不能为负数（0 = 不限）", 422)

    if revision_id is None and not use_latest_code:
        revision_id = _latest_revision_id(db, spider_id)

    # ---- V3 P4 运行模式：standalone | distributed ----
    mode_val = str(mode or "standalone").strip().lower()
    if mode_val not in ("standalone", "distributed"):
        raise RunCreateError("mode 只能是 standalone 或 distributed", 422)
    if mode_val == "distributed":
        if tgt is None:
            raise RunCreateError("分布式运行必须指定运行目标（{\"server_id\": n} / {\"labels\": {...}} / {\"any\": true}）", 422)
        if "node_id" in tgt:
            raise RunCreateError("分布式运行不支持旧执行器节点，请使用服务器 / 标签 / 任意目标", 400)
        if worker_count is None:
            worker_count = 1
        try:
            worker_count = int(worker_count)
        except (TypeError, ValueError):
            raise RunCreateError("worker_count 必须是整数", 422)
        if worker_count < 1 or worker_count > 64:
            raise RunCreateError("worker_count 必须在 1..64 之间", 422)
    else:
        worker_count = 1

    # ---- "本地"（不选目标）：有在线的本机 Agent 时改为该服务器的 v1 运行（V3 P2） ----
    hint = None
    if tgt is None:
        if not allow_local:
            raise RunCreateError("请指定运行目标 target（{\"server_id\": n} / {\"labels\": {...}} / {\"any\": true}）", 422)
        task_service.check_local_execution_allowed(actor)  # 开关 + 仅管理员（P0 限制不变）
        local_server = find_local_agent_server(db) if local_execution_mode() == "agent" else None
        if local_server is not None:
            tgt = {"server_id": local_server.id}
        else:
            if (app_settings.PROCESS_ROLE or "all").strip().lower() == "scheduler":
                raise RunCreateError(LOCAL_SPLIT_LEGACY_MESSAGE, 409)
            hint = LOCAL_AGENT_HINT
            logger.info(f"爬虫 {spider_id} 的本地运行使用旧本地执行器（LOCAL_EXECUTION_MODE="
                        f"{local_execution_mode()}，无在线本机 Agent）。{LOCAL_AGENT_HINT}")

    # ---- 旧执行器 / 本地：转调原服务（兼容） ----
    if tgt is None or "node_id" in tgt:
        if tgt is not None and not legacy_executors_enabled():
            raise RunCreateError(legacy_disabled_message(db, tgt.get("node_id")), 400)
        result = task_service.create_and_run_task(
            db,
            spider_id=spider_id,
            node_id=tgt["node_id"] if tgt else None,
            schedule_id=schedule_id,
            scheduled_for=scheduled_for,
            background_tasks=background_tasks,
            memory_limit=memory_limit,
            cpu_limit=cpu_limit,
            task_args=legacy_args_from(settings, spider_args, legacy_args),
            task_env=env,
            timeout_seconds=timeout_seconds,
            actor=actor,
            trigger=trigger,
            retry_of_run_id=retry_of_run_id,
            attempt=attempt,
            revision_id=revision_id,
        )
        result.setdefault("run_id", result.get("task_id"))
        # 最终合并快照（旧执行器路径：env 已随任务落库，补写结构化 settings / spider_args）
        run_id = result.get("task_id")
        if run_id:
            legacy_run = db.get(TaskInstance, int(run_id))
            if legacy_run is not None:
                legacy_run.settings = settings
                legacy_run.spider_args = spider_args
                if env:
                    legacy_run.env = env
                db.commit()
        if hint:
            result["hint"] = hint
        return result

    return _create_v1_run(
        db, spider_id=spider_id, target=tgt, settings=settings, spider_args=spider_args, env=env,
        legacy_args=legacy_args, timeout_seconds=timeout_seconds, memory_limit=memory_limit, cpu_limit=cpu_limit,
        revision_id=revision_id, actor=actor, trigger=trigger, schedule_id=schedule_id,
        scheduled_for=scheduled_for, retry_of_run_id=retry_of_run_id, attempt=attempt,
        mode=mode_val, worker_count=worker_count, cluster_connection_id=cluster_connection_id,
        project_name=project_name, resume_from_run_id=resume_from_run_id, checkpoint_dir=checkpoint_dir,
    )


def _latest_revision_id(db, spider_id: int) -> int:
    from app.models import CodeRevision
    spider = db.query(Spider).filter(Spider.id == spider_id).first()
    project = db.query(Project).filter(Project.id == spider.project_id).first() if spider else None
    if project is not None and project.current_revision_id:
        rev = db.query(CodeRevision).filter(CodeRevision.id == project.current_revision_id).first()
        if rev is not None and rev.status == "ready":
            return rev.id
    q = db.query(CodeRevision).filter(CodeRevision.status == "ready")
    if project is not None:
        q = q.filter(CodeRevision.project_id == project.id)
    else:
        q = q.filter(CodeRevision.spider_id == spider_id)
    rev = q.order_by(CodeRevision.seq.desc()).first()
    if rev is None:
        raise RunCreateError("该爬虫还没有代码版本，请使用最新代码运行（use_latest_code=true）", 400)
    return rev.id


def resolve_run_revision(db, spider, project, *, revision_id: Optional[int] = None,
                         use_latest_code: bool = True, created_by: Optional[int] = None):
    """解析运行使用的代码版本（V3 P3）：

    1. 显式 revision_id：校验归属（项目 / 旧按爬虫版本）与代码包可用；
    2. 项目有 current_revision_id（已发布版本）：固定使用当前版本（不再打包爬虫目录）；
    3. 项目没有当前版本（P1/P2 遗留的按爬虫版本）：回退到 snapshot_spider（按爬虫目录打包，保持兼容）。
    """
    from app.services import code_revision as revisions
    from app.services.code_dir import existing_spider_code_dir

    if revision_id is not None:
        rev = revisions.get_revision(db, revision_id)
        if not rev:
            raise RunCreateError("代码版本不存在", 400)
        if rev.project_id is not None and project is not None and int(rev.project_id) != int(project.id):
            raise RunCreateError("代码版本不存在", 400)
        if rev.spider_id is not None and int(rev.spider_id) != int(spider.id):
            raise RunCreateError("代码版本不存在", 400)
        try:
            revisions.ensure_available(rev)
        except revisions.RevisionUnavailable as e:
            raise RunCreateError(f"{e}，请使用最新代码运行（use_latest_code=true）", 400)
        revisions.touch_revision(db, rev)
        db.commit()
        return rev

    if project is not None and project.current_revision_id:
        rev = revisions.get_revision(db, project.current_revision_id)
        if rev is None:
            raise RunCreateError("项目当前版本不存在，请重新发布版本", 400)
        try:
            revisions.ensure_available(rev)
        except revisions.RevisionUnavailable as e:
            raise RunCreateError(f"项目当前版本不可用：{e}", 400)
        revisions.touch_revision(db, rev)
        db.commit()
        return rev

    # 兼容 P1/P2：没有项目当前版本 → 按爬虫目录打包（相同内容复用；use_latest_code=False 先用已有版本）
    if not use_latest_code:
        latest = (db.query(revisions.CodeRevision)
                  .filter(revisions.CodeRevision.project_id == spider.project_id,
                          revisions.CodeRevision.status == "ready")
                  .order_by(revisions.CodeRevision.seq.desc()).first())
        if latest is not None:
            try:
                revisions.ensure_available(latest)
                revisions.touch_revision(db, latest)
                db.commit()
                return latest
            except revisions.RevisionUnavailable:
                pass
    if not existing_spider_code_dir(spider.project_id, spider.id):
        raise RunCreateError("项目还没有当前版本，且旧爬虫代码目录不存在；请上传代码包或同步 Git", 400)
    try:
        return revisions.snapshot_spider(db, spider, created_by=created_by)
    except ValueError as e:
        raise RunCreateError(str(e), 400)


def _create_v1_run(db, *, spider_id, target, settings, spider_args, env, legacy_args, timeout_seconds,
                   memory_limit, cpu_limit, revision_id, actor, trigger, schedule_id, scheduled_for,
                   retry_of_run_id, attempt, mode="standalone", worker_count=1, cluster_connection_id=None,
                   project_name=None, resume_from_run_id=None, checkpoint_dir=None) -> dict:
    """Agent v1 运行：只落库排队（QUEUED = PENDING 且 claimed_at 为空），由 v1 Agent 领取；不派发旧执行器。"""
    from app.services import code_revision as revisions
    from app.services import task_service
    from app.services.code_dir import existing_spider_code_dir

    spider = db.query(Spider).filter(Spider.id == spider_id).first()
    if not spider:
        raise RunCreateError("爬虫不存在", 404)
    if spider.status == SpiderStatus.DISABLED:
        raise RunCreateError("爬虫已禁用，无法运行", 400)
    if not getattr(spider, "enabled", True) or getattr(spider, "missing", False):
        raise RunCreateError("爬虫已禁用或在当前版本中已不存在，无法运行", 400)
    project = db.query(Project).filter(Project.id == spider.project_id).first()
    team_id = project.team_id if project else spider.team_id

    server = None
    if "server_id" in target:
        server = _resolve_server(db, target["server_id"], team_id)
        if server.is_local and not task_service._is_admin(actor):
            raise RunCreateError(LOCAL_SERVER_ADMIN_ONLY_MESSAGE, 403)

    from app.services import runtime_config
    runtime = runtime_config.runtime_for_objects(project, spider)
    distributed = mode == "distributed"
    if distributed:
        if runtime.get("kind") == "docker":
            raise RunCreateError("分布式运行暂不支持 Docker 运行时，请改用 venv 或单机运行", 400)
        if getattr(spider, "checkpoint_enabled", False) or checkpoint_dir:
            raise RunCreateError("断点续爬只支持单机运行（分布式运行不支持检查点）", 400)
    elif checkpoint_dir is not None:
        checkpoint_dir = str(checkpoint_dir)[:512]
    elif getattr(spider, "checkpoint_enabled", False):
        checkpoint_dir = runtime_config.checkpoint_dir_key(spider.project_id, spider.id)
    conn = None
    if distributed:
        conn = _resolve_cluster_connection(db, cluster_connection_id, team_id, actor)
        if project_name is None:
            project_name = default_project_name(project, spider)
        else:
            try:
                project_name = validate_project_name(project_name)
            except ValueError as e:
                raise RunCreateError(str(e), 422)
        _check_distributed_capacity(db, target, team_id, worker_count, actor=actor)
        # 运行记录 settings 快照：只存集群连接引用占位符，绝不落 Redis 明文 / 密码
        snap = dict(settings or {})
        snap["PROJECT_NAME"] = project_name
        snap["REDIS_URL"] = f"{CLUSTER_REDIS_REF_PREFIX}{conn.id}"
        snap["CRON_ENABLED"] = False
        compat = (app_settings.DISTRIBUTED_SERIALIZATION_COMPAT or "").strip()
        if compat:
            snap["QUEUE_SERIALIZATION_COMPAT"] = compat
        settings = snap
        if checkpoint_dir is not None:
            checkpoint_dir = str(checkpoint_dir)[:512]
    elif cluster_connection_id is not None:
        raise RunCreateError("只有分布式运行支持 cluster_connection_id", 422)

    rev = resolve_run_revision(
        db, spider, project, revision_id=revision_id, use_latest_code=True,
        created_by=getattr(actor, "id", None),
    )

    effective_timeout = task_service.resolve_timeout(timeout_seconds, spider)
    now = cn_now()
    run = TaskInstance(
        team_id=team_id,
        project_id=spider.project_id,
        spider_id=spider.id,
        spider_name=spider.name,
        schedule_id=schedule_id,
        trigger=trigger or ("schedule" if schedule_id else "api"),
        triggered_by=getattr(actor, "id", None),
        scheduled_for=scheduled_for,
        expected_run_at=scheduled_for,
        retry_of_run_id=retry_of_run_id,
        attempt=attempt or 1,
        revision_id=rev.id,
        status=S.PENDING,
        desired_state="run",
        queued_at=now,
        created_at=now,
        node_id=None,
        server_id=server.id if server else None,
        server_name=server.name if server else None,
        target=target,
        deploy_mode=DeployMode.AGENT,
        settings=settings,
        spider_args=spider_args,
        env=env,
        legacy_args=legacy_args or None,
        timeout_seconds=effective_timeout or 0,
        memory_limit=memory_limit,
        cpu_limit=cpu_limit,
        distribution_mode="distributed" if distributed else "standalone",
        worker_count=worker_count if distributed else 1,
        redis_namespace=f"{project_name}:{spider.name}" if distributed else None,
        cluster_connection_id=conn.id if conn is not None else None,
        project_name=project_name if distributed else None,
        crawlo_version=runtime.get("crawlo_version"),
        resume_from_run_id=resume_from_run_id,
        checkpoint_dir=checkpoint_dir,
    )
    from app.services.log_store import get_log_store

    task_service._guarded_insert(db, spider, run)
    if distributed:
        for i in range(worker_count):
            wid = f"w{i}"
            db.add(RunWorker(run_id=run.id, server_id=None, worker_id=wid, status=S.PENDING.value,
                             log_path=get_log_store().relative_path(run.id, wid, run.created_at)))
    else:
        db.add(RunWorker(run_id=run.id, server_id=server.id if server else None, worker_id="w0",
                         status=S.PENDING.value,
                         log_path=get_log_store().relative_path(run.id, "w0", run.created_at)))
    db.commit()
    db.refresh(run)
    task_service._update_spider_run_stats(db, spider)
    return {
        "message": ((f"任务已排队，由本机 Agent（{server.name}）执行" if server.is_local
                     else f"任务已排队，等待服务器 {server.name} 的 Agent 领取") if server
                    else ("分布式任务已排队，等待匹配的服务器 Agent 领取各 worker"
                          if distributed else "任务已排队，等待匹配的服务器 Agent 领取")),
        "task_id": run.id,
        "run_id": run.id,
        "spider_id": spider.id,
        "mode": "agent",
        "target": target,
        "server_id": server.id if server else None,
        "server_name": server.name if server else None,
        "timeout_seconds": effective_timeout,
        "revision_id": rev.id,
        "code_digest": rev.digest,
        "distribution_mode": run.distribution_mode,
        "worker_count": run.worker_count,
        "cluster_connection_id": run.cluster_connection_id,
        "project_name": run.project_name,
        "workers": [f"w{i}" for i in range(run.worker_count or 1)] if distributed else ["w0"],
    }


def _resolve_cluster_connection(db, cluster_connection_id, team_id, actor) -> ClusterConnection:
    """解析分布式运行的集群连接：显式给出时校验存在 / 启用 / 可见 / 平台级仅管理员；
    未给出时默认取该团队启用的团队级连接。"""
    from app.core.permissions import Perm
    from app.services.task_service import has_platform_perm

    if cluster_connection_id is not None:
        try:
            cid = int(cluster_connection_id)
        except (TypeError, ValueError):
            raise RunCreateError("cluster_connection_id 必须是整数", 422)
        conn = db.get(ClusterConnection, cid)
        if conn is None:
            raise RunCreateError("集群连接不存在", 404)
        if conn.team_id is None:
            if not has_platform_perm(actor, Perm.PLATFORM_CREDENTIALS):
                raise RunCreateError("平台级集群连接仅平台管理员可选择（需要 platform:credentials）", 403)
        elif team_id is None or int(conn.team_id) != int(team_id):
            raise RunCreateError("集群连接不存在", 404)
        if not conn.is_active:
            raise RunCreateError("集群连接已停用", 400)
        return conn
    conn = (db.query(ClusterConnection)
            .filter(ClusterConnection.team_id == team_id, ClusterConnection.is_active == True)  # noqa: E712
            .order_by(ClusterConnection.id).first())
    if conn is None:
        raise RunCreateError("该团队未配置可用的集群连接（请先创建团队级集群连接，或由管理员显式指定平台级连接）", 400)
    return conn


def _check_distributed_capacity(db, target: dict, team_id: Optional[int], worker_count: int, actor=None) -> None:
    """校验目标（服务器 / 标签 / 任意）按服务器槽位能满足 N 个 worker。"""
    from app.services import agent_v1

    if "server_id" in target:
        server = db.get(Server, int(target["server_id"]))
        if server is None:
            raise RunCreateError("服务器不存在", 404)
        free = agent_v1.server_capacity(server) - agent_v1.server_held_count(db, server)
        if free < worker_count:
            raise RunCreateError(
                f"目标服务器 {server.name} 空闲槽位不足：需要 {worker_count} 个 worker，可用 {max(free, 0)}", 409)
        return
    wanted = target.get("labels") if isinstance(target, dict) else None
    servers = db.query(Server).filter(Server.admin_state == "active", Server.is_local.is_(False)).all()
    total = 0
    for server in servers:
        if not server_visible_to_team(server, team_id):
            continue
        if wanted:
            have = server.labels if isinstance(server.labels, dict) else {}
            if not all(k in have and str(have[k]) == str(v) for k, v in wanted.items()):
                continue
        caps = server.capabilities or {}
        runtimes = caps.get("runtimes") or ["venv"]
        if "venv" not in runtimes:
            continue
        free = agent_v1.server_capacity(server) - agent_v1.server_held_count(db, server)
        if free > 0:
            total += free
    if total < worker_count:
        raise RunCreateError(
            f"目标可用空闲槽位不足：需要 {worker_count} 个 worker，可用 {total}（可按目标分布的服务器槽位）", 409)


def run_target_of(run: TaskInstance) -> Optional[dict]:
    """重试 / 重跑用的目标：v1 运行沿用 target（旧数据没有 target 但写了 server_id 的按服务器）；旧运行按 node_id"""
    if isinstance(run.target, dict) and run.target:
        return run.target
    if run.node_id:
        return {"node_id": run.node_id}
    mode = run.deploy_mode.value if hasattr(run.deploy_mode, "value") else run.deploy_mode
    if run.server_id and mode == DeployMode.AGENT.value:
        return {"server_id": run.server_id}
    return None


def resolve_schedule_target(db, target: Any, team_id: Optional[int]) -> tuple:
    """调度的 target 校验：返回 (target 或 None, server_id 或 None, node_id 或 None)。

    指定服务器时校验存在与团队可见（不校验 admin_state：排空中的服务器可以先配置调度，触发时再判断）；
    ``{"node_id": n}`` 转成旧的 node_id 字段。"""
    tgt = normalize_target(target)
    if tgt is None:
        return None, None, None
    if "node_id" in tgt:
        if not legacy_executors_enabled():
            raise RunCreateError(legacy_disabled_message(db, tgt["node_id"]), 400)
        return None, None, tgt["node_id"]
    if "server_id" in tgt:
        server = db.get(Server, tgt["server_id"])
        if not server_visible_to_team(server, team_id):
            raise RunCreateError("服务器不存在", 404)
        return tgt, server.id, None
    return tgt, None, None

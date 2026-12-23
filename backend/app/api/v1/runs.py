"""
运行（run）统一入口（V3 计划 6.3）

- ``POST /runs``：创建运行（目标：服务器 / 标签 / 任意；兼容旧 node_id），见 services/run_service.py；
- ``GET /runs``：统一分页 ``{total, items}``，按爬虫 / 项目 / 调度 / 服务器 / 状态 / 来源 / 时间范围筛选，
  关联名称一次 join 取回；
- ``GET /runs/{id}``：详情（stats、finish_reason、attempt、revision、server、worker）。

旧入口 ``POST /spiders/{id}/run``、``POST /execution/tasks`` 保留，内部转调同一服务。
"""
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session, aliased

from app.core.access import get_spider_for_user, get_task_for_user, scope_tasks
from app.core.audit import AuditContext, audit_action, get_audit, no_audit
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.permissions import Perm, requires
from app.core.time_utils import cn_now
from app.models import (
    ClusterConnection, CodeRevision, Node, Project, RunWorker, Schedule, Server, Spider, TaskInstance, TaskStatus,
)

router = APIRouter(prefix="/runs", tags=["运行"])

TERMINAL = (TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.CANCELLED, TaskStatus.LOST)


class RunStopIn(BaseModel):
    keep_checkpoint: Optional[bool] = None


class RunResumeIn(BaseModel):
    use_latest_code: bool = False


class RunCreateIn(BaseModel):
    spider_id: int
    # {"server_id": n} | {"labels": {...}} | {"any": true}；兼容 {"node_id": n}
    target: Optional[Dict[str, Any]] = None
    node_id: Optional[int] = Field(None, description="兼容旧字段：旧执行器节点")
    settings: Optional[Dict[str, Any]] = Field(None, description="Crawlo 设置（-s KEY=VALUE）")
    spider_args: Optional[Dict[str, Any]] = Field(None, description="爬虫参数（-a key=value）")
    env: Optional[Dict[str, Any]] = None
    args: Optional[str] = Field(None, description="兼容旧字段：整串命令行参数，追加到命令末尾")
    timeout_seconds: Optional[int] = Field(None, ge=0, description="0 = 不限；空 = 爬虫配置或全局默认")
    resources: Optional[Dict[str, Any]] = Field(None, description='{"memory": "512m", "cpus": 1.0}')
    use_latest_code: bool = True
    revision_id: Optional[int] = None
    # V3 P4 分布式运行
    mode: str = Field("standalone", description="standalone | distributed")
    worker_count: Optional[int] = Field(None, ge=1, le=64)
    cluster_connection_id: Optional[int] = None
    project_name: Optional[str] = Field(None, max_length=64, description="Crawlo PROJECT_NAME；空 = 从项目 / 爬虫生成")
    resume_from_run_id: Optional[int] = None
    checkpoint_dir: Optional[str] = Field(None, max_length=512)


def _value(v):
    return v.value if hasattr(v, "value") else v


def _iso(dt):
    return dt.isoformat() if dt else None


def _duration(run: TaskInstance):
    if run.duration is not None:
        return float(run.duration)
    if run.started_at:
        end = run.finished_at or (None if run.status in TERMINAL else cn_now())
        if end:
            return round((end - run.started_at).total_seconds(), 1)
    return None


def _row(run: TaskInstance, spider_name, project_name, schedule_name, server_name, node_name) -> dict:
    from app.services import runtime_config
    spider_obj = getattr(run, "spider", None)
    return {
        "runtime": runtime_config.runtime_for_run(run),
        "has_checkpoint": bool(getattr(run, "has_checkpoint", False)),
        "checkpoint_enabled": bool(getattr(spider_obj, "checkpoint_enabled", False)) if spider_obj is not None else False,
        "resume_from_run_id": getattr(run, "resume_from_run_id", None),
        "id": run.id,
        "team_id": run.team_id,
        "spider_id": run.spider_id,
        "spider_name": spider_name or run.spider_name,
        "project_id": run.project_id,
        "project_name": project_name,
        "schedule_id": run.schedule_id,
        "schedule_name": schedule_name,
        "server_id": run.server_id,
        "server_name": server_name or run.server_name,
        "node_id": run.node_id,
        "node_name": node_name,
        "target": run.target,
        "deploy_mode": _value(run.deploy_mode),
        "distribution_mode": run.distribution_mode or "standalone",
        "worker_count": run.worker_count or 1,
        "cluster_connection_id": run.cluster_connection_id,
        "crawlo_project_name": run.project_name,
        "degraded": bool(isinstance(run.stats, dict) and run.stats.get("degraded")),
        "status": _value(run.status),
        "desired_state": run.desired_state,
        "trigger": run.trigger,
        "triggered_by": run.triggered_by,
        "attempt": run.attempt or 1,
        "retry_of_run_id": run.retry_of_run_id,
        "revision_id": run.revision_id,
        "finish_reason": run.finish_reason,
        "failure_class": run.failure_class,
        "exit_code": run.exit_code,
        "error_message": run.error_message,
        "created_at": _iso(run.created_at),
        "queued_at": _iso(run.queued_at),
        "claimed_at": _iso(run.claimed_at),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "duration": _duration(run),
        "timeout_seconds": run.timeout_seconds,
        "requests": run.requests or 0,
        "responses": run.responses or 0,
        "items": run.items if run.items is not None else (run.items_scraped or 0),
        "errors": run.errors if run.errors is not None else (run.errors_count or 0),
        "bytes": run.bytes or 0,
    }


def _base_query(db: Session):
    """运行 + 关联名称（一次 join）。服务器名优先当前名称，其次快照（服务器已删除）。"""
    node_server = aliased(Server)
    return (
        db.query(TaskInstance, Spider.name, Project.name, Schedule.name,
                 func.coalesce(Server.name, node_server.name), Node.name)
        .outerjoin(Spider, Spider.id == TaskInstance.spider_id)
        .outerjoin(Project, Project.id == TaskInstance.project_id)
        .outerjoin(Schedule, Schedule.id == TaskInstance.schedule_id)
        .outerjoin(Server, Server.id == TaskInstance.server_id)
        .outerjoin(Node, Node.id == TaskInstance.node_id)
        .outerjoin(node_server, node_server.id == Node.server_id)
    )


def _parse_time(value: Optional[str], name: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{name} 不是合法的 ISO 时间")
    if dt.tzinfo is not None:
        from zoneinfo import ZoneInfo
        dt = dt.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    return dt


def _status_list(value: Optional[str]):
    if not value:
        return None
    out = []
    for item in value.split(","):
        item = item.strip().lower()
        if not item:
            continue
        try:
            out.append(TaskStatus(item))
        except ValueError:
            raise HTTPException(status_code=422, detail=f"未知的状态：{item}")
    return out


@router.post("", status_code=201)
@audit_action("task.run", "task")
@requires(Perm.TASK_RUN)
def create_run(
    body: RunCreateIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """创建运行。目标为服务器 / 标签 / 任意时只排队等 Agent v1 领取（不派发旧执行器）；
    旧 node 目标走原执行器（LEGACY_EXECUTORS=false 时 400）。需要爬虫团队的 task:run。"""
    from app.services.run_service import RunCreateError, create_run as svc_create
    from app.services.task_service import DistributedNotAvailable

    spider = get_spider_for_user(db, current_user, body.spider_id, Perm.TASK_RUN)
    if body.target is None and body.node_id is None:
        raise HTTPException(status_code=422, detail="请指定运行目标 target（{\"server_id\": n} / {\"labels\": {...}} / {\"any\": true}）")
    trigger = "api" if getattr(current_user, "actor_type", "user") == "api_token" else "manual"
    try:
        result = svc_create(
            db, spider_id=spider.id, target=body.target, node_id=body.node_id,
            settings=body.settings, spider_args=body.spider_args, env=body.env, legacy_args=body.args,
            timeout_seconds=body.timeout_seconds, resources=body.resources,
            use_latest_code=body.use_latest_code, revision_id=body.revision_id,
            actor=current_user, trigger=trigger, background_tasks=background_tasks, allow_local=False,
            mode=body.mode, worker_count=body.worker_count, cluster_connection_id=body.cluster_connection_id,
            project_name=body.project_name, resume_from_run_id=body.resume_from_run_id,
            checkpoint_dir=body.checkpoint_dir,
        )
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except DistributedNotAvailable as e:
        raise HTTPException(status_code=501, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    run_id = result["task_id"]
    audit.log(resource_type="task", resource_id=run_id, resource_name=spider.name,
              detail=f"spider_id={spider.id}, target={result.get('target') or {'node_id': body.node_id}}, "
                     f"mode={body.mode}, workers={body.worker_count or 1}")
    db.commit()
    data = _detail(db, run_id)
    data["message"] = result.get("message")
    return data


@router.post("/preview")
@no_audit("只读预览：不创建运行、不解析密钥值")
@requires(Perm.TASK_RUN)
def preview_run(
    body: RunCreateIn,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """预览最终执行命令（3.0.x）：输入与 POST /runs 相同，返回四层合并后的参数、Agent 将执行的 argv
    （占位符原样）、环境变量（密钥只显示 secret:<名称>，不解析真实值）与选中的运行环境。不创建运行。"""
    from app.services.run_preview import preview_run as svc_preview
    from app.services.run_service import RunCreateError

    spider = get_spider_for_user(db, current_user, body.spider_id, Perm.TASK_RUN)
    try:
        return svc_preview(
            db, spider, actor=current_user, target=body.target, node_id=body.node_id,
            settings=body.settings, spider_args=body.spider_args, env=body.env, legacy_args=body.args,
            timeout_seconds=body.timeout_seconds, resources=body.resources, mode=body.mode,
            worker_count=body.worker_count, cluster_connection_id=body.cluster_connection_id,
            project_name=body.project_name,
        )
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("")
@requires(Perm.TASK_READ)
def list_runs(
    spider_id: Optional[int] = None,
    project_id: Optional[int] = None,
    schedule_id: Optional[int] = None,
    server_id: Optional[int] = None,
    node_id: Optional[int] = None,
    status: Optional[str] = Query(None, description="逗号分隔，如 running,pending"),
    trigger: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """运行列表：{total, items, skip, limit}（团队可见范围内，按 id 倒序）"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    query = scope_tasks(_base_query(db), db, current_user)
    if spider_id:
        query = query.filter(TaskInstance.spider_id == spider_id)
    if project_id:
        query = query.filter(TaskInstance.project_id == project_id)
    if schedule_id:
        query = query.filter(TaskInstance.schedule_id == schedule_id)
    if server_id:
        query = query.filter(TaskInstance.server_id == server_id)
    if node_id:
        query = query.filter(TaskInstance.node_id == node_id)
    statuses = _status_list(status)
    if statuses:
        query = query.filter(TaskInstance.status.in_(statuses))
    if trigger:
        query = query.filter(TaskInstance.trigger == trigger)
    start, end = _parse_time(created_from, "created_from"), _parse_time(created_to, "created_to")
    if start:
        query = query.filter(TaskInstance.created_at >= start)
    if end:
        query = query.filter(TaskInstance.created_at < end)
    total = query.order_by(None).count()
    rows = query.order_by(TaskInstance.id.desc()).offset(skip).limit(limit).all()
    return {"total": total, "items": [_row(*r) for r in rows], "skip": skip, "limit": limit}


def _mask_env(env) -> Optional[dict]:
    # 敏感键名与 secret:<name> 引用都显示 ******（V3 P3）
    from app.services.run_params import masked_env
    return masked_env(env)


def _detail(db: Session, run_id: int) -> dict:
    row = _base_query(db).filter(TaskInstance.id == run_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Task not found")
    run = row[0]
    data = _row(*row)
    rev = db.get(CodeRevision, run.revision_id) if run.revision_id else None
    server = db.get(Server, run.server_id) if run.server_id else None
    workers = db.query(RunWorker).filter(RunWorker.run_id == run.id).order_by(RunWorker.id).all()
    worker_server_names = {}
    worker_server_ids = {w.server_id for w in workers if w.server_id}
    if worker_server_ids:
        worker_server_names = {
            sid: name for sid, name in db.query(Server.id, Server.name).filter(Server.id.in_(worker_server_ids)).all()
        }
    cluster_conn = None
    if run.cluster_connection_id:
        from app.core.crypto import decrypt_text
        from app.services.cluster_service import parse_redis_endpoint
        conn = db.get(ClusterConnection, run.cluster_connection_id)
        if conn is not None:
            ep = parse_redis_endpoint(decrypt_text(conn.redis_url_enc))
            cluster_conn = {
                "id": conn.id, "name": conn.name, "team_id": conn.team_id, "is_active": bool(conn.is_active),
                "host": ep["host"], "port": ep["port"],
            }
    from app.services import runtime_config
    spider_obj = getattr(run, "spider", None)
    data.update({
        "runtime": runtime_config.runtime_for_run(run),
        "has_checkpoint": bool(getattr(run, "has_checkpoint", False)),
        "checkpoint_enabled": bool(getattr(spider_obj, "checkpoint_enabled", False)) if spider_obj is not None else False,
        "distribution_mode": run.distribution_mode or "standalone",
        "worker_count": run.worker_count or 1,
        "cluster_connection_id": run.cluster_connection_id,
        "cluster_connection": cluster_conn,
        "crawlo_project_name": run.project_name,
        "redis_namespace": run.redis_namespace,
        "resume_from_run_id": run.resume_from_run_id,
        "checkpoint_dir": run.checkpoint_dir,
        "degraded": bool(isinstance(run.stats, dict) and run.stats.get("degraded")),
        "stats": run.stats,
        "settings": run.settings,
        "spider_args": run.spider_args,
        "env": _mask_env(run.env),
        "args": run.legacy_args,
        "memory_limit": run.memory_limit,
        "cpu_limit": run.cpu_limit,
        "scheduled_for": _iso(run.scheduled_for),
        "last_heartbeat_at": _iso(run.last_heartbeat_at),
        "desired_state_at": _iso(run.desired_state_at),
        "crawlo_version": run.crawlo_version,
        "revision": ({"id": rev.id, "seq": rev.seq, "digest": rev.digest, "source": rev.source,
                      "git_commit": rev.git_commit, "created_at": _iso(rev.created_at)} if rev else None),
        "server": ({"id": server.id, "name": server.name, "host": server.host, "team_id": server.team_id,
                    "admin_state": server.admin_state, "agent_state": server.agent_state,
                    "agent_version": server.agent_version}
                   if server else ({"id": None, "name": run.server_name} if run.server_name else None)),
        "workers": [{"worker_id": w.worker_id, "server_id": w.server_id,
                     "server_name": worker_server_names.get(w.server_id) if w.server_id else None,
                     "status": w.status, "claimed_at": _iso(w.claimed_at),
                     "exit_code": w.exit_code, "last_heartbeat_at": _iso(w.last_heartbeat_at),
                     "log_path": w.log_path, "log_bytes": w.log_bytes} for w in workers],
    })
    # V3 P2：结构化指标视图（Crawlo 1.8 统计记录 / 旧执行器解析）、与上次成功运行的对比、时间线
    from app.services.run_metrics import build_metrics, compare_with_previous, timeline
    log_text = None
    if not run.stats:
        try:
            from app.services.task_logs import read_run_lines
            log_text = "\n".join(read_run_lines(run.id, 500, run.created_at))
        except Exception:
            log_text = None
    data["metrics"] = build_metrics(run, log_text)
    data["compare"] = compare_with_previous(db, run)
    data["timeline"] = timeline(run)
    return data


@router.get("/{run_id}")
@requires(Perm.TASK_READ)
def get_run(
    run_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """运行详情"""
    get_task_for_user(db, current_user, run_id)
    return _detail(db, run_id)


@router.post("/{run_id}/stop")
@audit_action("task.stop", "task")
@requires(Perm.TASK_RUN)
async def stop_run(
    run_id: int,
    keep_checkpoint: Optional[bool] = Query(None, description="停止并保留断点（SIGINT 优雅关闭）"),
    body: Optional[RunStopIn] = Body(None),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """停止运行（兼容旧 stop；keep_checkpoint=true 时发送 SIGINT 并保留检查点）"""
    from app.services.task_service import TaskStopError, stop_task_instance

    task = get_task_for_user(db, current_user, run_id, Perm.TASK_RUN)
    keep = bool(keep_checkpoint) or bool(body and body.keep_checkpoint)
    try:
        result = await stop_task_instance(db, task, keep_checkpoint=keep)
    except TaskStopError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    audit.log(resource_type="task", resource_id=task.id, resource_name=task.spider_name,
              team_id=task.team_id, detail=f"keep_checkpoint={keep}, status={result.get('status')}")
    db.commit()
    return result


@router.post("/{run_id}/resume")
@audit_action("task.resume", "task")
@requires(Perm.TASK_RUN)
def resume_run(
    run_id: int,
    body: Optional[RunResumeIn] = Body(None),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """从断点继续：要求原运行 has_checkpoint=true、服务器在线；固定同服务器、同 revision（可选用最新代码）"""
    from app.services.run_service import RunCreateError, create_run as svc_create

    task = get_task_for_user(db, current_user, run_id, Perm.TASK_RUN)
    if task.status not in TERMINAL:
        raise HTTPException(status_code=400, detail="运行尚未结束，无法从断点继续")
    if not bool(getattr(task, "has_checkpoint", False)):
        raise HTTPException(status_code=400, detail="该运行没有可用的检查点，无法从断点继续")
    if (getattr(task, "distribution_mode", None) or "standalone") == "distributed":
        raise HTTPException(status_code=400, detail="分布式运行不支持从断点继续")
    spider = db.get(Spider, task.spider_id) if task.spider_id else None
    if spider is None:
        raise HTTPException(status_code=400, detail="运行关联的爬虫已删除，无法从断点继续")
    if spider.status == "disabled" or getattr(spider, "enabled", True) is False or getattr(spider, "missing", False):
        raise HTTPException(status_code=400, detail="爬虫已禁用或在当前版本中不存在，无法从断点继续")
    if not task.server_id:
        raise HTTPException(status_code=400, detail="原运行没有关联服务器，无法从断点继续")
    server = db.get(Server, task.server_id)
    if server is None:
        raise HTTPException(status_code=400, detail="原运行所在的服务器已删除，无法从断点继续")
    if server.agent_state != "online":
        raise HTTPException(status_code=409, detail="服务器当前不在线，无法从断点继续")
    use_latest = bool(body and body.use_latest_code)
    settings = dict(task.settings) if isinstance(task.settings, dict) else None
    spider_args = dict(task.spider_args) if isinstance(task.spider_args, dict) else None
    env = dict(task.env) if isinstance(task.env, dict) else None
    try:
        result = svc_create(
            db, spider_id=spider.id, target={"server_id": task.server_id},
            settings=settings, spider_args=spider_args, env=env, legacy_args=task.legacy_args,
            timeout_seconds=task.timeout_seconds, memory_limit=task.memory_limit, cpu_limit=task.cpu_limit,
            use_latest_code=use_latest, revision_id=None if use_latest else task.revision_id,
            actor=current_user, trigger="resume", resume_from_run_id=task.id,
            checkpoint_dir=task.checkpoint_dir, mode="standalone", allow_local=False,
        )
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    new_id = result["task_id"]
    audit.log(resource_type="task", resource_id=new_id, resource_name=spider.name,
              team_id=task.team_id,
              detail=f"resume_from_run_id={task.id}, use_latest_code={use_latest}")
    db.commit()
    data = _detail(db, new_id)
    data["message"] = result.get("message")
    data["resume_from_run_id"] = task.id
    return data

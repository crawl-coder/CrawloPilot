"""
任务管理 API

提供任务执行、停止、状态查询、日志查看等接口
"""

import asyncio
import logging
import shutil
from datetime import timedelta
from app.core.time_utils import cn_now
from typing import List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, BackgroundTasks, Query
from sqlalchemy.orm import Session

from app.core.audit import AuditContext, audit_action, get_audit
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.permissions import Perm, requires
from app.models import TaskInstance, TaskStatus, Spider, User, DeployMode
from app.services import agent_wake
from app.schemas.task import TaskCreate, TaskResponse, TaskStatusResponse, TaskLogResponse
from app.core.access import get_spider_for_user, get_task_for_user, get_schedule_for_user, scope_tasks

router = APIRouter(prefix="/execution", tags=["execution"])

logger = logging.getLogger(__name__)


def _get_executor_for_task(task):
    """按任务的部署模式返回对应执行器（复用公共执行器注册表）"""
    from app.services.executor_registry import get_executor_for_task
    return get_executor_for_task(task)


def _is_remote_mode(task) -> bool:
    """deploy_mode 是 ssh/docker/agent 或有 process_id 时，需要通过执行器取运行态数据。
    兼容 Enum 与字符串两种 deploy_mode（老数据是字符串）。
    """
    if getattr(task, 'process_id', None):
        return True
    dm = getattr(task, 'deploy_mode', None)
    if dm is None:
        return False
    dm_val = dm.value if hasattr(dm, "value") else str(dm)
    return dm_val in ('ssh', 'docker', 'agent')


def _mode_value(task) -> str:
    dm = getattr(task, 'deploy_mode', None)
    if dm is None:
        return 'local'
    return dm.value if hasattr(dm, "value") else str(dm)


def _is_v1_agent_task(task) -> bool:
    """Agent 协议 v1 运行（含分布式；旧 Agent / SSH / Docker / 本地走原执行器）"""
    if getattr(task, "distribution_mode", None) == "distributed":
        return True
    return (_mode_value(task) == "agent" and getattr(task, "node_id", None) is None
            and (getattr(task, "server_id", None) is not None or getattr(task, "target", None) is not None))


# 单次日志请求最多返回的行数
MAX_LOG_TAIL = 10000


def _has_store_logs(task) -> bool:
    from app.services.log_store import get_log_store
    try:
        return bool(get_log_store().workers(task.id, created_at=task.created_at))
    except Exception:
        return False


@router.post("/tasks", response_model=TaskResponse)
@audit_action("task.run", "task")
@requires(Perm.TASK_RUN)
def create_and_execute_task(
    task_data: TaskCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """
    创建并执行任务（委托统一任务服务，按节点自动分发 local/ssh/docker/agent）

    - **spider_id**: 爬虫 ID
    - **git_url**: Git 仓库地址 (可选)
    - **git_branch**: Git 分支
    - **node_id**: 节点 ID (可选)
    - **memory_limit**: 内存限制
    - **cpu_limit**: CPU 限制
    - **timeout**: 超时时间
    """
    from app.services.task_service import DistributedNotAvailable, DISTRIBUTED_UNAVAILABLE_MESSAGE
    from app.services.run_service import RunCreateError, create_run

    get_spider_for_user(db, current_user, task_data.spider_id, Perm.TASK_RUN)
    try:
        if (task_data.distribution_mode or "standalone") != "standalone":
            raise DistributedNotAvailable(DISTRIBUTED_UNAVAILABLE_MESSAGE)
        # V3 P2：转调统一创建服务（同 POST /runs）；target 为新字段，node_id 为旧执行器
        result = create_run(
            db,
            spider_id=int(task_data.spider_id),
            target=task_data.target,
            node_id=int(task_data.node_id) if task_data.node_id else None,
            background_tasks=background_tasks,
            memory_limit=task_data.memory_limit,
            cpu_limit=task_data.cpu_limit,
            timeout_seconds=task_data.timeout,
            actor=current_user,
            trigger="manual",
        )
    except DistributedNotAvailable as e:
        raise HTTPException(status_code=501, detail=str(e))
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    task = db.query(TaskInstance).filter(TaskInstance.id == result["task_id"]).first()
    spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
    audit.log(resource_type="task", resource_id=task.id, resource_name=spider.name if spider else "",
              detail=f"spider_id={task.spider_id}, deploy={task.deploy_mode}, dist={task.distribution_mode}")
    db.commit()
    return TaskResponse(
        id=task.id,
        spider_id=task.spider_id,
        spider_name=spider.name if spider else task.spider_name,
        status=task.status,
        deploy_mode=task.deploy_mode or "local",
        node_id=task.node_id,
        server_id=task.server_id,
        server_name=task.server_name,
        target=task.target,
        created_at=task.created_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
        hint=result.get("hint"),
    )


@router.post("/tasks/distributed")
@audit_action("task.run_distributed", "task")
@requires(Perm.TASK_RUN)
def create_distributed_tasks(
    spider_id: Optional[int] = None,
    node_ids: Optional[List[int]] = Body(None, embed=True),
    shared_redis_url: str = None,
    worker_count: int = 1,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """模式 C（多节点共享队列）：V3 重做，当前返回 501"""
    from app.services.task_service import DISTRIBUTED_UNAVAILABLE_MESSAGE
    if spider_id is not None:
        get_spider_for_user(db, current_user, spider_id, Perm.TASK_RUN)
    raise HTTPException(status_code=501, detail=DISTRIBUTED_UNAVAILABLE_MESSAGE)


@router.post("/tasks/{task_id}/pause")
@audit_action("task.pause", "task")
@requires(Perm.TASK_RUN)
async def pause_task(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """暂停任务（task:run）"""
    get_task_for_user(db, current_user, task_id, Perm.TASK_RUN)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    # 检查任务状态
    if task.status != TaskStatus.RUNNING:
        raise HTTPException(status_code=400, detail=f"Cannot pause task in {task.status} status")

    # V3 P4：Agent v1（含分布式）暂停只写 desired_state，由 pending_commands 下发 pause / cluster pause
    if _is_v1_agent_task(task):
        task.desired_state = "pause"
        task.desired_state_at = cn_now()
        agent_wake.mark_run(db, task.id)  # 提交后唤醒该服务器挂起中的 claim 长轮询
        db.commit()
        return {"message": "已请求暂停（等待 Agent 执行 cluster pause / SIGSTOP）", "task_id": str(task_id),
                "desired_state": "pause"}
    
    executor = _get_executor_for_task(task)
    from app.services.executor_protocol import supports_pause
    if not supports_pause(executor):
        mode = getattr(task, 'deploy_mode', 'unknown')
        raise HTTPException(status_code=400, detail=f"{mode} 模式暂不支持暂停/恢复")
    ok = await executor.pause_task(task_id)
    if not ok:
        raise HTTPException(status_code=500, detail="暂停任务失败（进程不存在或已结束）")

    return {
        "message": "Pause task requested",
        "task_id": task_id,
    }


@router.post("/tasks/{task_id}/resume")
@audit_action("task.resume", "task")
@requires(Perm.TASK_RUN)
async def resume_task(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """恢复任务（task:run）"""
    get_task_for_user(db, current_user, task_id, Perm.TASK_RUN)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    # 检查任务状态
    if task.status != TaskStatus.PAUSED:
        raise HTTPException(status_code=400, detail=f"Cannot resume task in {task.status} status")

    # V3 P4：Agent v1（含分布式）恢复只写 desired_state，由 pending_commands 下发 resume / cluster resume
    if _is_v1_agent_task(task):
        task.desired_state = "run"
        task.desired_state_at = cn_now()
        agent_wake.mark_run(db, task.id)  # 提交后唤醒该服务器挂起中的 claim 长轮询
        db.commit()
        return {"message": "已请求恢复（等待 Agent 执行 cluster resume / SIGCONT）", "task_id": str(task_id),
                "desired_state": "run"}
    
    executor = _get_executor_for_task(task)
    from app.services.executor_protocol import supports_pause
    if not supports_pause(executor):
        mode = getattr(task, 'deploy_mode', 'unknown')
        raise HTTPException(status_code=400, detail=f"{mode} 模式暂不支持暂停/恢复")
    ok = await executor.resume_task(task_id)
    if not ok:
        raise HTTPException(status_code=500, detail="恢复任务失败（进程不存在或已结束）")

    return {
        "message": "Resume task requested",
        "task_id": task_id,
    }


@router.post("/tasks/{task_id}/stop")
@audit_action("task.stop", "task")
@requires(Perm.TASK_RUN)
async def stop_task(
    task_id: str,
    keep_checkpoint: bool = Query(False, description="停止并保留断点（Agent v1）"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """停止任务（RUNNING / PENDING / PAUSED）

    找得到执行器句柄才停止；Agent 任务写停止标记（排队中的直接取消）；
    找不到句柄时返回 409，任务状态保持不变（不再无条件写 CANCELLED）。
    """
    get_task_for_user(db, current_user, task_id, Perm.TASK_RUN)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    from app.services.task_service import stop_task_instance, TaskStopError
    try:
        result = await stop_task_instance(db, task, keep_checkpoint=keep_checkpoint)
    except TaskStopError as e:
        logger.warning(f"Stop task {task_id} 失败: {e}")
        raise HTTPException(status_code=e.status_code, detail=str(e))

    return result


@router.get("/tasks/{task_id}/status", response_model=TaskStatusResponse)
@requires(Perm.TASK_READ)
def get_task_status(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取任务状态"""
    get_task_for_user(db, current_user, task_id)
    # 查询数据库
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    # 尝试获取容器/本地状态
    container_status = None
    local_metrics = {}
    
    # 有进程（本地 PID / 远程 PID / 容器 ID）时从对应执行器获取实时状态
    if _is_remote_mode(task):
        try:
            executor = _get_executor_for_task(task)
            status = executor.get_task_status(task_id)
            if status:
                container_status = status.get('status', 'unknown')
                local_metrics = {
                    'pages_crawled': status.get('pages_crawled', 0),
                    'items_scraped': status.get('items_scraped', 0),
                    'errors_count': status.get('errors_count', 0),
                }
        except Exception as e:
            logger.warning(f"获取执行器状态失败: {e}")
    
    # 计算 duration
    duration = None
    if task.duration is not None:
        duration = float(task.duration)
    elif task.started_at and task.finished_at:
        duration = (task.finished_at - task.started_at).total_seconds()
    elif task.started_at and task.status not in (
        TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.LOST,
        TaskStatus.CANCELLED, TaskStatus.TIMEOUT,
    ):
        # 运行中：实时返回已运行秒数（北京时间）
        from app.core.time_utils import cn_now
        duration = round((cn_now() - task.started_at).total_seconds(), 1)
    
    return TaskStatusResponse(
        task_id=task_id,
        db_status=task.status.value if hasattr(task.status, 'value') else str(task.status),
        container_status=container_status,
        container_id=task.container_id,
        started_at=task.started_at,
        finished_at=task.finished_at,
        error_message=getattr(task, 'error_message', None),
        duration=duration
    )


@router.get("/tasks/{task_id}/logs", response_model=TaskLogResponse)
@requires(Perm.TASK_READ)
async def get_task_logs(
    task_id: str,
    tail: int = 100,
    level: Optional[str] = None,
    since: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取任务日志

    - **tail**: 返回末尾 N 行（默认 100）
    - **level**: 按级别过滤（ERROR/WARN/INFO，对日志文本做关键词匹配）
    - **since**: 按时间过滤，如 `1h`（最近1小时）、`30m`、`1d`
    """
    get_task_for_user(db, current_user, task_id)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    from app.services.task_logs import make_line_filter, read_run_tail, tail_text, task_log_path

    tail = max(1, min(int(tail or 100), MAX_LOG_TAIL))
    predicate = make_line_filter(level, since)
    mode = _mode_value(task)
    log_path = task_log_path(task.id)
    lines = []

    if mode != 'ssh' and (log_path.exists() or _has_store_logs(task)):
        # 本地 / Agent / 已结束的 Docker 任务：LogStore（新路径 + 旧路径兼容）倒读，过滤先于截取
        lines = await asyncio.to_thread(read_run_tail, task.id, tail, predicate, task.created_at)
    elif _is_remote_mode(task):
        # 运行中的 SSH / Docker 任务：日志在远端，过滤时多取一些再截取
        fetch = tail if predicate is None else min(tail * 20, MAX_LOG_TAIL * 2)
        try:
            executor = _get_executor_for_task(task)
            text = await asyncio.to_thread(executor.get_task_logs, str(task.id), fetch)
            lines = tail_text(text or '', tail, predicate)
        except Exception as e:
            logger.warning(f"获取执行器日志失败: {e}")

    # V3 P3：输出时按运行 env 中引用的密钥值掩码
    from app.services.run_params import mask_text, secret_values_for_run
    mask_values = secret_values_for_run(db, task)
    if mask_values:
        lines = [mask_text(ln, mask_values) for ln in lines]
    return TaskLogResponse(
        task_id=task_id,
        logs='\n'.join(lines),
        total_lines=len(lines),
    )


@router.get("/tasks")
@requires(Perm.TASK_READ)
def list_tasks(
    spider_id: Optional[str] = None,
    schedule_id: Optional[int] = None,
    node_id: Optional[int] = None,
    server_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    查询任务列表

    - **spider_id**: 爬虫 ID (可选)
    - **schedule_id**: 调度 ID (可选)
    - **node_id**: 节点 ID (可选)
    - **status**: 任务状态 (可选)
    - **limit**: 返回数量限制
    - **offset**: 偏移量
    """
    from app.core.pagination import clamp_pagination
    offset, limit = clamp_pagination(offset, limit, default_limit=50)
    query = scope_tasks(db.query(TaskInstance), db, current_user)

    if spider_id:
        query = query.filter(TaskInstance.spider_id == spider_id)

    if schedule_id:
        query = query.filter(TaskInstance.schedule_id == schedule_id)

    if node_id:
        query = query.filter(TaskInstance.node_id == node_id)

    if server_id:
        query = query.filter(TaskInstance.server_id == server_id)

    if status:
        query = query.filter(TaskInstance.status == status)

    total = query.count()
    tasks = query.order_by(TaskInstance.id.desc()).offset(offset).limit(limit).all()

    result = []
    for task in tasks:
        try:
            spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
            result.append(_serialize_task(task, spider))
        except Exception:
            import logging
            logger = logging.getLogger(__name__)
            logger.warning("Failed to serialize task %s, skipping", task.id, exc_info=True)

    return {
        "total": total,
        "items": result,
        "skip": offset,
        "limit": limit
    }


# ==================== 静态子路径（必须注册在 /tasks/{task_id} 之前） ====================

@router.get("/tasks/running")
@requires(Perm.TASK_READ)
def get_running_tasks(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取运行中的任务"""
    tasks = scope_tasks(db.query(TaskInstance), db, current_user).filter(
        TaskInstance.status.in_([TaskStatus.RUNNING, TaskStatus.PENDING, TaskStatus.PAUSED, TaskStatus.STOPPING])
    ).order_by(TaskInstance.created_at.desc()).all()
    return [_serialize_task(t) for t in tasks]


@router.get("/tasks/stats/summary")
@requires(Perm.TASK_READ)
def get_task_stats(
    schedule_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取任务统计概览"""
    query = scope_tasks(db.query(TaskInstance), db, current_user)
    if schedule_id:
        query = query.filter(TaskInstance.schedule_id == schedule_id)

    total = query.count()
    running = query.filter(TaskInstance.status == TaskStatus.RUNNING).count()
    success = query.filter(TaskInstance.status == TaskStatus.SUCCESS).count()
    failed = query.filter(TaskInstance.status == TaskStatus.FAILED).count()
    today = query.filter(
        TaskInstance.created_at >= cn_now() - timedelta(days=1)
    ).count()

    return {
        "total": total,
        "running": running,
        "failed": failed,
        "success": success,
        "today": today,
        "success_rate": round(success / total * 100, 2) if total > 0 else 0,
    }


@router.get("/tasks/recent")
@requires(Perm.TASK_READ)
def get_recent_tasks(
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取最近的任务"""
    from app.core.pagination import clamp_pagination
    _, limit = clamp_pagination(0, limit, default_limit=100)
    tasks = scope_tasks(db.query(TaskInstance), db, current_user).order_by(
        TaskInstance.created_at.desc()
    ).limit(limit).all()
    return [_serialize_task(t) for t in tasks]


@router.get("/tasks/schedule/{schedule_id}")
@requires(Perm.SCHEDULE_READ, Perm.TASK_READ)
def get_tasks_by_schedule(
    schedule_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取指定调度的任务"""
    from app.core.pagination import clamp_pagination
    _, limit = clamp_pagination(0, limit, default_limit=50)
    get_schedule_for_user(db, current_user, schedule_id)
    tasks = db.query(TaskInstance).filter(
        TaskInstance.schedule_id == schedule_id
    ).order_by(TaskInstance.created_at.desc()).limit(limit).all()
    return [_serialize_task(t) for t in tasks]


@router.get("/tasks/status/{status}")
@requires(Perm.TASK_READ)
def get_tasks_by_status(
    status: str,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取指定状态的任务"""
    from app.core.pagination import clamp_pagination
    _, limit = clamp_pagination(0, limit, default_limit=50)
    try:
        task_status = TaskStatus(status)
    except ValueError:
        raise HTTPException(status_code=400, detail="无效的任务状态")

    tasks = scope_tasks(db.query(TaskInstance), db, current_user).filter(
        TaskInstance.status == task_status
    ).order_by(TaskInstance.created_at.desc()).limit(limit).all()
    return [_serialize_task(t) for t in tasks]


def _serialize_task(task: TaskInstance, spider: Optional[Spider] = None) -> dict:
    """任务序列化（供列表/详情复用）"""
    if spider is None:
        spider = task.spider
    # 实时执行时长：任务未结束时按 started_at 到当前时间估算（北京时间）
    duration = float(task.duration) if task.duration is not None else None
    if duration is None and task.started_at and task.status not in (
        TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.LOST,
        TaskStatus.CANCELLED, TaskStatus.TIMEOUT,
    ):
        from app.core.time_utils import cn_now
        duration = round((cn_now() - task.started_at).total_seconds(), 1)
    from app.services import runtime_config
    return {
        "id": task.id,
        "spider_id": task.spider_id,
        "runtime": runtime_config.runtime_for_objects(
            getattr(spider, "project", None) if spider is not None else None, spider),
        "has_checkpoint": bool(getattr(task, "has_checkpoint", False)),
        "checkpoint_enabled": bool(getattr(spider, "checkpoint_enabled", False)) if spider is not None else False,
        "resume_from_run_id": getattr(task, "resume_from_run_id", None),
        "checkpoint_dir": getattr(task, "checkpoint_dir", None),
        "spider_name": spider.name if spider else task.spider_name,
        "project_id": spider.project_id if spider else None,
        "project_name": spider.project.name if spider and spider.project else None,
        "status": task.status.value if hasattr(task.status, "value") else task.status,
        "schedule_id": task.schedule_id,
        "worker_node": task.worker_node,
        "container_id": task.container_id,
        "node_id": task.node_id,
        "node_name": task.node.name if task.node else None,
        # V3 P2：Agent v1 服务器（服务器已删除时为名称快照）与创建目标
        "server_id": task.server_id,
        "server_name": (task.server.name if task.server else None) or task.server_name
                       or (task.node.server.name if task.node and task.node.server else None),
        "target": task.target,
        "deploy_mode": task.deploy_mode.value if hasattr(task.deploy_mode, "value") else task.deploy_mode,
        "memory_limit": task.memory_limit,
        "cpu_limit": task.cpu_limit,
        "process_id": task.process_id,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
        "duration": duration,
        "error_message": task.error_message,
        "pages_crawled": task.pages_crawled or 0,
        "items_scraped": task.items_scraped or 0,
        "errors_count": task.errors_count or 0,
        "log_url": task.log_url,
        # V3 P1 run 字段（新增，前端可按需使用）
        "team_id": task.team_id,
        "trigger": task.trigger,
        "triggered_by": task.triggered_by,
        "scheduled_for": task.scheduled_for.isoformat() if task.scheduled_for else None,
        "retry_of_run_id": task.retry_of_run_id,
        "attempt": task.attempt or 1,
        "revision_id": task.revision_id,
        "code_digest": task.revision.digest if task.revision else None,
        "revision_seq": task.revision.seq if task.revision else None,
        "desired_state": task.desired_state,
        "finish_reason": task.finish_reason,
        "failure_class": task.failure_class,
        "exit_code": task.exit_code,
        "timeout_seconds": task.timeout_seconds,
        "queued_at": task.queued_at.isoformat() if task.queued_at else None,
        "claimed_at": task.claimed_at.isoformat() if task.claimed_at else None,
        "last_heartbeat_at": task.last_heartbeat_at.isoformat() if task.last_heartbeat_at else None,
        "requests": task.requests or 0,
        "responses": task.responses if task.responses is not None else (task.pages_crawled or 0),
        "items": task.items if task.items is not None else (task.items_scraped or 0),
        "errors": task.errors if task.errors is not None else (task.errors_count or 0),
        "bytes": task.bytes or 0,
    }


@router.get("/tasks/{task_id}")
@requires(Perm.TASK_READ)
def get_task_detail(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取任务完整详情（供执行详情页使用）"""
    get_task_for_user(db, current_user, task_id)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
    data = _serialize_task(task, spider)

    # 附带实时进程状态（按部署模式取对应执行器）
    process_status = None
    if _is_remote_mode(task):
        try:
            executor = _get_executor_for_task(task)
            process_status = executor.get_task_status(str(task.id))
        except Exception as e:
            logger.warning(f"获取执行器进程状态失败: {e}")

    data["process_status"] = process_status
    return data


@router.post("/tasks/{task_id}/retry")
@audit_action("task.retry", "task")
@requires(Perm.TASK_RUN)
def retry_task(
    task_id: str,
    background_tasks: BackgroundTasks,
    use_latest_code: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    重试任务（终态任务：失败/超时/失联=纠错重跑，成功/取消=再跑一次）

    V3 P1：trigger=retry、retry_of_run_id=原任务、attempt+1；沿用原任务的代码版本（revision_id）、
    节点、参数、schedule_id / scheduled_for。`use_latest_code=true` 时改用当前代码目录重新打包的版本。
    """
    get_task_for_user(db, current_user, task_id, Perm.TASK_RUN)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    from app.services.task_service import retry_run
    try:
        result = retry_run(db, task, actor=current_user, use_latest_code=use_latest_code,
                           background_tasks=background_tasks)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # create_and_run_task 返回任务信息 dict（含 task_id/mode 等）
    return {"message": "任务重试已提交", **result}


@router.delete("/tasks/{task_id}")
@audit_action("task.delete", "task")
@requires(Perm.TASK_DELETE)
async def delete_task(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """删除任务记录（task:delete）"""
    get_task_for_user(db, current_user, task_id, Perm.TASK_DELETE)
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    # 如果任务正在运行,先按部署模式停止对应执行器
    if task.status in [TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.STOPPING]:
        try:
            from app.services.executor_registry import get_executor_for_task
            executor = get_executor_for_task(task)
            await executor.stop_task(str(task_id))
        except Exception as e:
            logger.warning(f"停止任务失败: {e}")
    
    # 删库与删日志目录（可能很大）放进线程池，不阻塞事件循环；会话只是顺序交给工作线程使用
    await asyncio.to_thread(_delete_task_records, db, task, audit)
    return {"message": "Task deleted successfully"}


def _delete_task_records(db: Session, task: TaskInstance, audit: AuditContext) -> None:
    audit.log(resource_type="task", resource_id=task.id, resource_name=task.spider_name,
              detail=f"status={getattr(task.status, 'value', task.status)}")
    # 子表显式删除：MySQL 外键 ON DELETE CASCADE 会处理，SQLite 默认不检查外键会留下孤儿行；
    # SQLite 删除最新一条运行后自增 ID 会被复用，新运行若继承旧的 run_event（seq 去重）/ run_worker /
    # 日志文件（按 offset 追加会被当成重叠跳过），会被判失联或日志错乱（E2E 发现）
    from app.models import RunEvent, RunWorker
    from app.services.log_store import get_log_store
    log_dir = get_log_store().run_dir(task.id, task.created_at)
    db.query(RunEvent).filter(RunEvent.run_id == task.id).delete(synchronize_session=False)
    db.query(RunWorker).filter(RunWorker.run_id == task.id).delete(synchronize_session=False)
    db.delete(task)
    db.commit()
    shutil.rmtree(log_dir, ignore_errors=True)

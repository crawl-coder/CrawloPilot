"""
定时任务调度 API

一爬虫可配置多条调度。POST /schedules 始终新增，修改走 PUT /schedules/{id}，
启停走 enable/disable。列表页复用同一套接口。
"""
from datetime import datetime, timedelta
from app.core.time_utils import cn_now
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models import Node, Schedule, ScheduleType, Spider, TaskInstance, User
from app.core.access import get_schedule_for_user, get_spider_for_user, scope_schedules
from app.core.audit import AuditContext, audit_action, diff_changes, get_audit
from app.core.permissions import Perm

router = APIRouter(prefix="/schedules", tags=["定时任务"])


# ==================== Schemas ====================

class ScheduleCreate(BaseModel):
    """创建/更新调度（对同一爬虫 upsert，V1 一对一）"""
    spider_id: int
    name: Optional[str] = None
    node_id: Optional[int] = None  # 旧执行器节点（target 为空时生效）
    # V3 P2：{"server_id": n} | {"labels": {...}} | {"any": true}；非空时触发创建 Agent v1 运行
    target: Optional[Dict] = None
    schedule_type: str = "cron"  # cron / interval / once
    cron_expr: Optional[str] = None
    interval_seconds: Optional[int] = None
    run_at: Optional[datetime] = None
    timezone: str = "Asia/Shanghai"
    max_concurrency: int = 1
    timeout_seconds: int = 3600
    enabled: bool = True
    description: Optional[str] = None
    args: Optional[str] = None      # 命令行参数（触发时追加到启动命令）
    env: Optional[Dict[str, str]] = None  # 额外环境变量
    settings: Optional[Dict] = None  # Crawlo 设置（-s）
    spider_args: Optional[Dict] = None  # 爬虫参数（-a）


class ScheduleUpdate(BaseModel):
    name: Optional[str] = None
    node_id: Optional[int] = None
    target: Optional[Dict] = None
    schedule_type: Optional[str] = None
    cron_expr: Optional[str] = None
    interval_seconds: Optional[int] = None
    run_at: Optional[datetime] = None
    timezone: Optional[str] = None
    max_concurrency: Optional[int] = None
    timeout_seconds: Optional[int] = None
    enabled: Optional[bool] = None
    description: Optional[str] = None
    args: Optional[str] = None
    env: Optional[Dict[str, str]] = None
    settings: Optional[Dict] = None
    spider_args: Optional[Dict] = None


class ScheduleOut(BaseModel):
    id: int
    name: Optional[str] = None
    project_id: int
    spider_id: Optional[int] = None
    spider_name: Optional[str] = None
    node_id: Optional[int] = None
    target: Optional[Dict] = None
    server_id: Optional[int] = None
    schedule_type: str
    cron_expr: Optional[str] = None
    interval_seconds: Optional[int] = None
    run_at: Optional[datetime] = None
    timezone: str
    max_concurrency: int
    timeout_seconds: int
    enabled: bool
    next_run_time: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    last_run_status: Optional[str] = None
    last_run_task_id: Optional[int] = None
    run_count: int = 0
    description: Optional[str] = None
    args: Optional[str] = None
    env: Optional[Dict[str, str]] = None
    settings: Optional[Dict] = None
    spider_args: Optional[Dict] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# ==================== 工具函数 ====================

def _to_cn_naive(dt: datetime, tz: str) -> datetime:
    """输入时间按调度时区解释，转北京时间（Asia/Shanghai）naive 存储

    数据库时间统一中国时区，调度 run_at/next_run_time 不再存 UTC。
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return dt.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)


def _next_schedule_seq(db, spider_id: int) -> int:
    """同一爬虫下的调度序号（用于默认名称去重）"""
    count = (
        db.query(Schedule)
        .filter(Schedule.spider_id == spider_id)
        .count()
    )
    return count + 1


def _validate_payload(schedule_type: str, cron_expr, interval_seconds, run_at, timezone,
                      require_future_once: bool = False):
    """校验触发规则，非法抛 HTTPException(400)"""
    try:
        ZoneInfo(timezone)
    except Exception:
        raise HTTPException(status_code=400, detail=f"无效的时区: {timezone}")

    if schedule_type == "cron":
        if not cron_expr:
            raise HTTPException(status_code=400, detail="cron 类型必须提供 cron_expr")
        try:
            CronTrigger.from_crontab(cron_expr, timezone=ZoneInfo(timezone))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"无效的 cron 表达式: {e}")
    elif schedule_type == "interval":
        if not interval_seconds or interval_seconds < 60:
            raise HTTPException(status_code=400, detail="interval 的间隔必须 >= 60 秒")
    elif schedule_type == "once":
        if not run_at:
            raise HTTPException(status_code=400, detail="once 类型必须提供 run_at")
        if require_future_once and _to_cn_naive(run_at, timezone) <= cn_now():
            raise HTTPException(status_code=400, detail="once 类型的运行时间必须是将来的时间")
    else:
        raise HTTPException(status_code=400, detail=f"不支持的调度类型: {schedule_type}")


def _apply_payload(sched: Schedule, payload: dict):
    """把 payload 应用到 Schedule 行（含类型切换时清理无关字段）"""
    if "name" in payload and payload["name"] is not None:
        sched.name = payload["name"]
    if "node_id" in payload:
        # 显式传 null 表示清空节点（改回本地执行）
        sched.node_id = payload["node_id"] or None
    if "timezone" in payload and payload["timezone"]:
        sched.timezone = payload["timezone"]
    if "max_concurrency" in payload and payload["max_concurrency"] is not None:
        sched.max_concurrency = payload["max_concurrency"]
    if "timeout_seconds" in payload and payload["timeout_seconds"] is not None:
        sched.timeout_seconds = payload["timeout_seconds"]
    if "description" in payload:
        sched.description = payload["description"]
    if "enabled" in payload:
        sched.enabled = payload["enabled"]

    new_type = payload.get("schedule_type")
    if new_type and new_type != sched.schedule_type.value:
        sched.schedule_type = ScheduleType(new_type)
        # 类型切换，清理其他触发字段
        sched.cron_expr = None
        sched.interval_seconds = None
        sched.run_at = None

    if sched.schedule_type == ScheduleType.CRON:
        if "cron_expr" in payload:
            sched.cron_expr = payload["cron_expr"]
    elif sched.schedule_type == ScheduleType.INTERVAL:
        if "interval_seconds" in payload:
            sched.interval_seconds = payload["interval_seconds"]
    elif sched.schedule_type == ScheduleType.ONCE:
        if "run_at" in payload and payload["run_at"] is not None:
            sched.run_at = _to_cn_naive(payload["run_at"], sched.timezone or "Asia/Shanghai")


def _serialize(sched: Schedule) -> ScheduleOut:
    return ScheduleOut(
        id=sched.id,
        name=sched.name,
        project_id=sched.project_id,
        spider_id=sched.spider_id,
        spider_name=sched.spider_name,
        node_id=sched.node_id,
        target=sched.target,
        server_id=sched.server_id,
        schedule_type=sched.schedule_type.value,
        cron_expr=sched.cron_expr,
        interval_seconds=sched.interval_seconds,
        run_at=sched.run_at,
        timezone=sched.timezone or "Asia/Shanghai",
        max_concurrency=sched.max_concurrency or 1,
        timeout_seconds=sched.timeout_seconds or 3600,
        enabled=sched.enabled,
        next_run_time=sched.next_run_time,
        last_run_at=sched.last_run_at,
        last_run_status=sched.last_run_status,
        last_run_task_id=sched.last_run_task_id,
        run_count=sched.run_count or 0,
        description=sched.description,
        args=(sched.retry_strategy or {}).get("args") if isinstance(sched.retry_strategy, dict) else None,
        env=_sched_params(sched)[2],
        settings=_sched_params(sched)[1],
        spider_args=_sched_params(sched)[0],
        created_at=sched.created_at,
        updated_at=sched.updated_at,
    )


def _node_server_id(db, node_id) -> Optional[int]:
    if not node_id:
        return None
    node = db.query(Node).get(node_id)
    return node.server_id if node else None


def _resolve_target(db, target, team_id, node_id):
    """调度目标：target 优先（服务器 / 标签 / 任意），否则旧 node_id。返回 (target, server_id, node_id)"""
    from app.services.run_service import RunCreateError, resolve_schedule_target
    try:
        tgt, server_id, target_node = resolve_schedule_target(db, target, team_id)
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    if tgt is not None:
        return tgt, server_id, None
    node_id = target_node or node_id
    if node_id:
        node = db.query(Node).get(node_id)
        if not node:
            raise HTTPException(status_code=404, detail="节点不存在")
        return None, node.server_id, node.id
    return None, None, None


def _sched_params(sched: Schedule):
    """调度参数 (spider_args, settings, env)：新列优先，旧 retry_strategy 只读兼容"""
    from app.services.run_params import schedule_effective_params
    return schedule_effective_params(sched)


def _validate_schedule_params(env, settings, spider_args):
    """校验调度参数并返回规范的 (spider_args, settings, env)。"""
    from app.services.run_service import RunCreateError, check_params
    try:
        settings, spider_args, env = check_params(settings, spider_args, env)
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return spider_args, settings, env


def _legacy_args_json(sched: Schedule) -> Optional[dict]:
    """retry_strategy 只保留旧字段 args（新参数已迁到独立列）"""
    legacy = dict(sched.retry_strategy) if isinstance(sched.retry_strategy, dict) else {}
    legacy.pop("env", None)
    legacy.pop("settings", None)
    legacy.pop("spider_args", None)
    return legacy or None


def _reload_schedule(schedule_id: int) -> Schedule:
    """调度同步后从全新会话读回（避免旧会话快照读到过期值）"""
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        sched = db.query(Schedule).get(schedule_id)
        if not sched:
            raise HTTPException(status_code=404, detail="调度不存在")
        return _serialize(sched)
    finally:
        db.close()


def _get_schedule_or_404(db, schedule_id) -> Schedule:
    sched = db.query(Schedule).get(schedule_id)
    if not sched:
        raise HTTPException(status_code=404, detail="调度不存在")
    return sched


# ==================== API ====================

@router.get("", response_model=List[ScheduleOut])
async def list_schedules(
    project_id: Optional[int] = None,
    team_id: Optional[int] = None,
    spider_id: Optional[int] = None,
    enabled: Optional[bool] = None,
    include_deleted: bool = False,
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """调度列表（可按项目/爬虫/状态筛选；默认不显示已软删除的调度）"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=50)
    query = scope_schedules(db.query(Schedule), db, current_user)
    if not include_deleted:
        query = query.filter(Schedule.deleted_at.is_(None))
    if project_id:
        query = query.filter(Schedule.project_id == project_id)
    if team_id:
        from app.models import Project
        query = query.filter(Schedule.project_id.in_(db.query(Project.id).filter(Project.team_id == team_id)))
    if spider_id:
        query = query.filter(Schedule.spider_id == spider_id)
    if enabled is not None:
        query = query.filter(Schedule.enabled == enabled)
    return [
        _serialize(s)
        for s in query.order_by(Schedule.created_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    ]


@router.get("/preview")
async def preview_schedule(
    schedule_type: str,
    cron_expr: Optional[str] = None,
    interval_seconds: Optional[int] = None,
    run_at: Optional[datetime] = None,
    timezone: str = "Asia/Shanghai",
    count: int = 5,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """预览下次 N 次运行时间"""
    _validate_payload(schedule_type, cron_expr, interval_seconds, run_at, timezone)
    tz = ZoneInfo(timezone)
    try:
        if schedule_type == "cron":
            trigger = CronTrigger.from_crontab(cron_expr, timezone=tz)
        elif schedule_type == "interval":
            trigger = IntervalTrigger(seconds=interval_seconds)
        else:
            trigger = None
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"触发规则无效: {e}")

    if schedule_type == "once":
        return {"runs": [run_at], "timezone": timezone}

    now = datetime.now(tz)
    runs = []
    for _ in range(min(max(count, 1), 20)):
        next_time = trigger.get_next_fire_time(None, now)
        if next_time is None:
            break
        runs.append(next_time)
        now = next_time + timedelta(seconds=1)
    return {"runs": runs, "timezone": timezone}


@router.post("", response_model=ScheduleOut, status_code=201)
@audit_action("schedule.create", "schedule")
async def create_schedule(
    data: ScheduleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """创建调度（一爬虫可多条，始终新增；修改走 PUT /schedules/{id}）。需要爬虫所属团队的 schedule:write。"""
    get_spider_for_user(db, current_user, data.spider_id, Perm.SCHEDULE_WRITE)
    spider = db.query(Spider).filter(Spider.id == data.spider_id).first()
    if not spider:
        raise HTTPException(status_code=404, detail="爬虫不存在")
    team_id = spider.project.team_id if spider.project else spider.team_id
    target, target_server_id, node_id = _resolve_target(db, data.target, team_id, data.node_id)
    sched_spider_args, sched_settings, sched_env = _validate_schedule_params(
        data.env, data.settings, data.spider_args)
    legacy = {"args": data.args} if data.args not in (None, "") else None

    _validate_payload(
        data.schedule_type, data.cron_expr, data.interval_seconds, data.run_at, data.timezone,
        require_future_once=data.enabled,
    )

    sched = Schedule(
        name=data.name or f"{spider.name}-调度-{_next_schedule_seq(db, spider.id)}",
        project_id=spider.project_id,
        team_id=spider.project.team_id if spider.project else spider.team_id,
        spider_id=spider.id,
        spider_name=spider.name,
        node_id=node_id,
        target=target,
        server_id=target_server_id,
        schedule_type=ScheduleType(data.schedule_type),
        cron_expr=data.cron_expr if data.schedule_type == "cron" else None,
        interval_seconds=data.interval_seconds if data.schedule_type == "interval" else None,
        run_at=_to_cn_naive(data.run_at, data.timezone) if data.schedule_type == "once" and data.run_at else None,
        timezone=data.timezone,
        max_concurrency=data.max_concurrency,
        timeout_seconds=data.timeout_seconds,
        enabled=data.enabled,
        description=data.description,
        created_by=current_user.id,
        retry_strategy=legacy,
        spider_args=sched_spider_args,
        settings=sched_settings,
        env=sched_env,
    )
    db.add(sched)
    db.flush()
    audit.log(resource=sched, detail=f"spider_id={spider.id}, type={data.schedule_type}",
              changes={k: {"from": None, "to": v} for k, v in data.dict().items() if v is not None})
    db.commit()
    from app.services.scheduler_service import get_scheduler_service
    get_scheduler_service().sync_schedule(sched.id)
    return _reload_schedule(sched.id)


@router.get("/{schedule_id}", response_model=ScheduleOut)
async def get_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    get_schedule_for_user(db, current_user, schedule_id)
    return _serialize(_get_schedule_or_404(db, schedule_id))


@router.put("/{schedule_id}", response_model=ScheduleOut)
@router.patch("/{schedule_id}", response_model=ScheduleOut)
@audit_action("schedule.update", "schedule")
async def update_schedule(
    schedule_id: int,
    data: ScheduleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    get_schedule_for_user(db, current_user, schedule_id, Perm.SCHEDULE_WRITE)
    sched = _get_schedule_or_404(db, schedule_id)
    if sched.deleted_at:
        raise HTTPException(status_code=410, detail="调度已删除，不可修改")
    payload = data.dict(exclude_unset=True)
    extra_keys = ("args", "env", "settings", "spider_args")
    old_params = {"spider_args": _sched_params(sched)[0], "settings": _sched_params(sched)[1],
                  "env": _sched_params(sched)[2],
                  "args": (sched.retry_strategy or {}).get("args") if isinstance(sched.retry_strategy, dict) else None}
    changes = diff_changes(sched, {k: v for k, v in payload.items() if k not in extra_keys + ("target",)})
    for k in extra_keys:
        if k in payload:
            changes[k] = {"from": old_params[k], "to": payload[k]}
    if "target" in payload:
        changes["target"] = {"from": sched.target, "to": payload["target"]}
        team_id = sched.project.team_id if sched.project else sched.team_id
        target, target_server_id, node_id = _resolve_target(db, payload.pop("target"), team_id,
                                                            payload.get("node_id", sched.node_id))
        sched.target, sched.server_id = target, target_server_id
        payload["node_id"] = node_id if target is None else None
    elif "node_id" in payload and payload["node_id"]:
        _resolve_target(db, None, None, payload["node_id"])
        sched.target = None
    _apply_payload(sched, payload)
    if not sched.target:
        sched.server_id = _node_server_id(db, sched.node_id)
    if any(k in payload for k in extra_keys):
        # V3 P3：新参数写独立列。旧 retry_strategy 里被挪用的 env/settings/spider_args
        # 先整体提升到新列（未修改的 key 保留旧值），retry_strategy 只剩旧 args。
        legacy = dict(sched.retry_strategy) if isinstance(sched.retry_strategy, dict) else {}
        if "env" in payload:
            sched.env = payload["env"]
        elif sched.env is None:
            sched.env = old_params["env"]
        if "settings" in payload:
            sched.settings = payload["settings"]
        elif sched.settings is None:
            sched.settings = old_params["settings"]
        if "spider_args" in payload:
            sched.spider_args = payload["spider_args"]
        elif sched.spider_args is None:
            sched.spider_args = old_params["spider_args"]
        legacy_args = payload["args"] if "args" in payload else old_params["args"]
        sched.retry_strategy = {"args": legacy_args} if legacy_args not in (None, "", {}) else None
        sched.spider_args, sched.settings, sched.env = _validate_schedule_params(
            sched.env, sched.settings, sched.spider_args)
    # 更新后按最新类型/字段整体校验
    _validate_payload(
        sched.schedule_type.value,
        sched.cron_expr,
        sched.interval_seconds,
        sched.run_at,
        sched.timezone or "Asia/Shanghai",
    )
    # once 未来时间检查：仅在改动 run_at 或重新启用时触发，避免编辑历史 once 调度被误伤
    # 注意 sched.run_at 已是中国时区 naive（库存储格式），直接与 cn_now() 比较
    if (
        sched.enabled
        and sched.schedule_type == ScheduleType.ONCE
        and ("run_at" in payload or payload.get("enabled") is True)
        and sched.run_at
        and sched.run_at <= cn_now()
    ):
        raise HTTPException(status_code=400, detail="once 类型的运行时间必须是将来的时间")
    audit.log(resource=sched, changes=changes)
    db.commit()
    from app.services.scheduler_service import get_scheduler_service
    get_scheduler_service().sync_schedule(sched.id)
    return _reload_schedule(sched.id)


@router.delete("/{schedule_id}")
@audit_action("schedule.delete", "schedule")
async def delete_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """软删除调度（设置 deleted_at，保留任务历史关联，不删行）"""
    get_schedule_for_user(db, current_user, schedule_id, Perm.SCHEDULE_WRITE)
    sched = _get_schedule_or_404(db, schedule_id)
    if sched.deleted_at:
        raise HTTPException(status_code=410, detail="调度已删除")
    from app.services.scheduler_service import get_scheduler_service
    get_scheduler_service().remove_schedule(sched.id)
    # B3：软删除（设置 deleted_at），不再置空 task_instance.schedule_id
    # 任务历史完整保留调度关联，调度 history 接口仍可查询
    sched.deleted_at = cn_now()
    sched.enabled = False
    audit.log(resource=sched)
    db.commit()
    return {"message": "调度已删除"}


@router.post("/{schedule_id}/enable", response_model=ScheduleOut)
@audit_action("schedule.enable", "schedule")
async def enable_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    get_schedule_for_user(db, current_user, schedule_id, Perm.SCHEDULE_WRITE)
    sched = _get_schedule_or_404(db, schedule_id)
    if sched.deleted_at:
        raise HTTPException(status_code=410, detail="调度已删除，不可启停")
    audit.log(resource=sched, changes={"enabled": {"from": bool(sched.enabled), "to": True}})
    sched.enabled = True
    db.commit()
    from app.services.scheduler_service import get_scheduler_service
    get_scheduler_service().sync_schedule(sched.id)
    return _reload_schedule(sched.id)


@router.post("/{schedule_id}/disable", response_model=ScheduleOut)
@audit_action("schedule.disable", "schedule")
async def disable_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """停用：保留行、置 enabled=false、移除 job（不删配置）"""
    get_schedule_for_user(db, current_user, schedule_id, Perm.SCHEDULE_WRITE)
    sched = _get_schedule_or_404(db, schedule_id)
    if sched.deleted_at:
        raise HTTPException(status_code=410, detail="调度已删除，不可启停")
    audit.log(resource=sched, changes={"enabled": {"from": bool(sched.enabled), "to": False}})
    sched.enabled = False
    sched.next_run_time = None
    db.commit()
    from app.services.scheduler_service import get_scheduler_service
    get_scheduler_service().remove_schedule(sched.id)
    db.refresh(sched)
    return _serialize(sched)


@router.post("/{schedule_id}/run-now")
@audit_action("schedule.run_now", "schedule")
async def run_schedule_now(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """立即执行一次（不改变周期；schedule:write）"""
    get_schedule_for_user(db, current_user, schedule_id, Perm.SCHEDULE_WRITE)
    sched = _get_schedule_or_404(db, schedule_id)
    if sched.deleted_at:
        raise HTTPException(status_code=410, detail="调度已删除，不可运行")
    from app.services.scheduler_service import get_scheduler_service
    result = get_scheduler_service().run_now(sched.id) or {}
    if not result.get("ok"):
        # 被并发守卫拦截返回 409，其余创建失败返回 400；不再谎报成功
        raise HTTPException(
            status_code=409 if result.get("blocked") else 400,
            detail=f"立即执行失败：{result.get('reason') or '未知原因'}",
        )
    audit.log(resource=sched, detail=f"task_id={result.get('task_id')}")
    db.commit()
    return {"message": "已触发立即执行", "schedule_id": sched.id,
            "task_id": result.get("task_id"), "mode": result.get("mode")}


@router.get("/{schedule_id}/history")
async def schedule_history(
    schedule_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """该调度的运行历史（任务列表）"""
    from app.core.pagination import clamp_pagination
    _, limit = clamp_pagination(0, limit, default_limit=20)
    get_schedule_for_user(db, current_user, schedule_id)
    _get_schedule_or_404(db, schedule_id)
    tasks = (
        db.query(TaskInstance)
        .filter(TaskInstance.schedule_id == schedule_id)
        .order_by(TaskInstance.id.desc())
        .limit(min(max(limit, 1), 100))
        .all()
    )
    return [
        {
            "id": t.id,
            "status": t.status.value,
            "spider_name": t.spider_name,
            "started_at": t.started_at,
            "finished_at": t.finished_at,
            "duration": float(t.duration) if t.duration is not None else None,
            "pages_crawled": t.pages_crawled,
            "items_scraped": t.items_scraped,
        }
        for t in tasks
    ]

"""
运行状态机：状态转换的唯一入口（V3 计划 5.1，P1）

所有对 task_instance.status 的写入都经过 `transition()`：条件 UPDATE（`WHERE id=? AND status IN from_set`），
返回是否生效；终态不可覆盖（终态不能出现在 from_set 里）；每次生效的转换在同一事务内写一条 event_outbox。

状态映射（P1 不改枚举值，只新增 STOPPING、LOST）：

| 计划 5.1   | P1 存储（TaskStatus）                | 说明 |
|------------|--------------------------------------|------|
| QUEUED     | PENDING 且 claimed_at 为空            | 已创建、未被执行器处理 |
| PREPARING  | PENDING 且 claimed_at 非空            | 推送式执行器（本地 / SSH / Docker）已开始准备（解包、装依赖、上传、建镜像）；Agent 协议 v1 前 Agent 领取即 RUNNING |
| RUNNING    | RUNNING                              | 进程已启动（started_at 在首次进入 RUNNING 时写） |
| PAUSED     | PAUSED                               | |
| STOPPING   | STOPPING（新增）                      | 用户请求停止（desired_state=stop），等执行器确认 |
| SUCCEEDED  | SUCCESS                              | |
| FAILED     | FAILED                               | failure_class 说明原因（no_capacity / env_error / prepare_timeout / ...） |
| TIMEOUT    | TIMEOUT                              | |
| CANCELLED  | CANCELLED                            | |
| LOST       | LOST（新增）                          | 只由 reaper 写：心跳超期、停止宽限期内无心跳 |

合法转换（ALLOWED）：

    PENDING  → RUNNING | FAILED | CANCELLED | TIMEOUT | LOST
    RUNNING  → PAUSED | STOPPING | SUCCESS | FAILED | TIMEOUT | CANCELLED | LOST
    PAUSED   → RUNNING | STOPPING | SUCCESS | FAILED | TIMEOUT | CANCELLED | LOST
    STOPPING → CANCELLED | FAILED | TIMEOUT | LOST
    终态      → （无）

控制面只直接做两种转换：排队中取消（PENDING → CANCELLED）、进入 STOPPING；其余由执行器 / Agent 回报、reaper 写入。
执行器在 STOPPING 状态下回报的任何终态都记为 CANCELLED（用户已要求停止，进程因此退出）。
"""
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

from sqlalchemy import and_, func, or_, update

from app.core.database import SessionLocal
from app.core.time_utils import cn_now
from app.models import EventOutbox, RunWorker, Schedule, Spider, TaskInstance, TaskStatus

logger = logging.getLogger(__name__)

S = TaskStatus

ACTIVE_STATUSES = frozenset({S.PENDING, S.RUNNING, S.PAUSED, S.STOPPING})
TERMINAL_STATUSES = frozenset({S.SUCCESS, S.FAILED, S.TIMEOUT, S.CANCELLED, S.LOST})
# 有进程在跑（或应该在跑）的状态：心跳判定对象
LIVE_STATUSES = frozenset({S.RUNNING, S.PAUSED, S.STOPPING})

ALLOWED: Dict[TaskStatus, frozenset] = {
    S.PENDING: frozenset({S.RUNNING, S.FAILED, S.CANCELLED, S.TIMEOUT, S.LOST}),
    S.RUNNING: frozenset({S.PAUSED, S.STOPPING, S.SUCCESS, S.FAILED, S.TIMEOUT, S.CANCELLED, S.LOST}),
    S.PAUSED: frozenset({S.RUNNING, S.STOPPING, S.SUCCESS, S.FAILED, S.TIMEOUT, S.CANCELLED, S.LOST}),
    S.STOPPING: frozenset({S.CANCELLED, S.FAILED, S.TIMEOUT, S.LOST}),
}

# 计划 5.1 的状态名 → P1 存储值
PLAN_TO_STORAGE = {
    "QUEUED": S.PENDING, "PREPARING": S.PENDING, "RUNNING": S.RUNNING, "PAUSED": S.PAUSED,
    "STOPPING": S.STOPPING, "SUCCEEDED": S.SUCCESS, "FAILED": S.FAILED, "TIMEOUT": S.TIMEOUT,
    "CANCELLED": S.CANCELLED, "LOST": S.LOST,
}


class InvalidTransition(ValueError):
    """from_set 中存在不允许转到目标状态的状态（含终态）"""


def plan_state(run) -> str:
    """把一条运行记录映射成计划 5.1 的状态名（展示 / 事件用）"""
    status = _as_status(run.status)
    if status == S.PENDING:
        return "PREPARING" if getattr(run, "claimed_at", None) else "QUEUED"
    if status == S.SUCCESS:
        return "SUCCEEDED"
    return status.name


def _as_status(value) -> TaskStatus:
    return value if isinstance(value, TaskStatus) else TaskStatus(value)


def _normalize(from_set) -> frozenset:
    if isinstance(from_set, (TaskStatus, str)):
        from_set = [from_set]
    return frozenset(_as_status(s) for s in from_set)


def check_transition(from_set: Iterable, to: TaskStatus) -> frozenset:
    """校验 from_set 中每个状态都允许转到 to；返回规范化后的 from_set"""
    to = _as_status(to)
    states = _normalize(from_set)
    if not states:
        raise InvalidTransition("from_set 不能为空")
    bad = [s.value for s in states if to not in ALLOWED.get(s, frozenset())]
    if bad:
        raise InvalidTransition(f"不允许的状态转换: {bad} → {to.value}")
    return states


def _status_value(v) -> Optional[str]:
    if v is None:
        return None
    return v.value if hasattr(v, "value") else str(v)


def transition(db, run_id, from_set, to, *, commit: bool = True, event: Optional[Dict[str, Any]] = None,
               where=None, **fields) -> bool:
    """条件 UPDATE：仅当当前状态在 from_set 中时转到 to，同时写入 fields。

    - 终态不可覆盖（终态不在任何 from_set 的合法集合里，传入即抛 InvalidTransition）；
    - 进入终态默认写 finished_at（未显式给出时）并回填 duration；
    - 首次进入 RUNNING 写 started_at；进入 RUNNING / PAUSED 视为一次心跳；
    - 进入 STOPPING 默认 desired_state=stop；
    - 生效时在同一事务内写 event_outbox，并同步 run_worker.status；
    - commit=True 时提交（调用方会话里此前的改动一并提交）；
    - where：附加的 SQL 条件（如 reaper 要求"心跳仍然超期"），与状态条件在同一条 UPDATE 里判断。
    返回 True 表示本次转换生效。
    """
    to = _as_status(to)
    states = check_transition(from_set, to)
    rid = int(run_id)
    now = cn_now()

    values = dict(fields)
    values["status"] = to
    if to in TERMINAL_STATUSES:
        values.setdefault("finished_at", now)
    if to == S.RUNNING:
        values.setdefault("started_at", func.coalesce(TaskInstance.started_at, now))
    if to in (S.RUNNING, S.PAUSED):
        values.setdefault("last_heartbeat_at", now)
    if to == S.STOPPING:
        values.setdefault("desired_state", "stop")
    if "desired_state" in values:
        values.setdefault("desired_state_at", now)

    prev_row = db.query(TaskInstance.status, TaskInstance.distribution_mode).filter(
        TaskInstance.id == rid).first()
    prev = prev_row[0] if prev_row is not None else None
    is_distributed = prev_row is not None and (prev_row[1] or "standalone") == "distributed"
    stmt = update(TaskInstance).where(TaskInstance.id == rid, TaskInstance.status.in_(list(states)))
    if where is not None:
        stmt = stmt.where(where)
    result = db.execute(stmt.values(**values).execution_options(synchronize_session=False))
    if not result.rowcount:
        logger.debug(f"[run {rid}] 转换 {sorted(s.value for s in states)} → {to.value} 未生效（当前 {_status_value(prev)}）")
        return False

    row = db.query(
        TaskInstance.started_at, TaskInstance.finished_at, TaskInstance.spider_id, TaskInstance.schedule_id,
        TaskInstance.team_id, TaskInstance.project_id, TaskInstance.node_id, TaskInstance.server_id,
    ).filter(TaskInstance.id == rid).one()
    if to in TERMINAL_STATUSES and row.started_at and row.finished_at and "duration" not in fields:
        db.execute(
            update(TaskInstance).where(TaskInstance.id == rid)
            .values(duration=round(max((row.finished_at - row.started_at).total_seconds(), 0), 2))
            .execution_options(synchronize_session=False)
        )

    if not is_distributed:
        # 单机运行：worker 状态跟随 run 状态（原行为）；分布式运行各 worker 状态独立，由聚合逻辑维护
        worker_values = {"status": to.value, "updated_at": now}
        if to in (S.RUNNING, S.PAUSED):
            worker_values["last_heartbeat_at"] = now
        if fields.get("exit_code") is not None:
            worker_values["exit_code"] = fields["exit_code"]
        db.execute(update(RunWorker).where(RunWorker.run_id == rid).values(**worker_values)
                   .execution_options(synchronize_session=False))
    else:
        # 分布式：进入 STOPPING 时把尚未被领取的 worker 直接记为 CANCELLED，避免聚合永远等不到它们；
        # run 进入终态（取消 / 失联 / 宽限收敛）时把尚未终态的 worker 同步为该终态。
        if to == S.STOPPING:
            db.execute(update(RunWorker)
                       .where(RunWorker.run_id == rid, RunWorker.server_id.is_(None),
                              RunWorker.status == "pending")
                       .values(status=S.CANCELLED.value, updated_at=now)
                       .execution_options(synchronize_session=False))
        elif to in TERMINAL_STATUSES:
            terminal_values = ("success", "failed", "timeout", "cancelled", "lost")
            db.execute(update(RunWorker)
                       .where(RunWorker.run_id == rid,
                              or_(RunWorker.status.is_(None),
                                  RunWorker.status.notin_(list(terminal_values))))
                       .values(status=to.value, updated_at=now)
                       .execution_options(synchronize_session=False))

    payload = {
        "run_id": rid,
        "from": _status_value(prev) if prev is not None and _as_status(prev) in states else None,
        "to": to.value,
        "spider_id": row.spider_id,
        "schedule_id": row.schedule_id,
        "team_id": row.team_id,
        "project_id": row.project_id,
        "node_id": row.node_id,
        "server_id": row.server_id,
        "at": now.isoformat(),
    }
    for key in ("failure_class", "finish_reason", "error_message", "exit_code", "desired_state"):
        if fields.get(key) is not None:
            payload[key] = fields[key] if key != "error_message" else str(fields[key])[:500]
    if event:
        payload.update(event)
    db.add(EventOutbox(type=f"run.{to.value}", payload=payload, created_at=now))
    if commit:
        db.commit()
    logger.info(f"[run {rid}] {_status_value(prev)} → {to.value}")
    return True


# ==================== 心跳 / 领取 ====================

def heartbeat(run_id, db=None, **fields) -> bool:
    """执行器心跳：更新 last_heartbeat_at（仅非终态），可附带统计字段。返回是否更新到。"""
    own = db is None
    db = db or SessionLocal()
    try:
        now = cn_now()
        res = db.execute(
            update(TaskInstance)
            .where(TaskInstance.id == int(run_id), TaskInstance.status.in_(list(ACTIVE_STATUSES)))
            .values(last_heartbeat_at=now, **fields)
            .execution_options(synchronize_session=False)
        )
        if res.rowcount:
            db.execute(update(RunWorker).where(RunWorker.run_id == int(run_id))
                       .values(last_heartbeat_at=now).execution_options(synchronize_session=False))
        db.commit()
        return bool(res.rowcount)
    except Exception as e:
        logger.warning(f"[run {run_id}] 心跳写入失败: {e}")
        db.rollback()
        return False
    finally:
        if own:
            db.close()


def mark_claimed(run_id, db=None, **fields) -> bool:
    """推送式执行器开始处理（QUEUED → PREPARING）：PENDING 且未领取时写 claimed_at。"""
    own = db is None
    db = db or SessionLocal()
    try:
        now = cn_now()
        res = db.execute(
            update(TaskInstance)
            .where(TaskInstance.id == int(run_id), TaskInstance.status == S.PENDING,
                   TaskInstance.claimed_at.is_(None))
            .values(claimed_at=now, last_heartbeat_at=now, **fields)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        return bool(res.rowcount)
    finally:
        if own:
            db.close()


def is_active(run_id, db=None) -> bool:
    own = db is None
    db = db or SessionLocal()
    try:
        status = db.query(TaskInstance.status).filter(TaskInstance.id == int(run_id)).scalar()
        return status is not None and _as_status(status) in ACTIVE_STATUSES
    finally:
        if own:
            db.close()


def stale_cutoff(now: Optional[datetime] = None) -> datetime:
    from datetime import timedelta
    from app.core.config import settings
    return (now or cn_now()) - timedelta(seconds=settings.RUN_HEARTBEAT_TIMEOUT_SECONDS)


def counted_active_filter(now: Optional[datetime] = None):
    """并发守卫计数用的过滤条件：活跃状态，但排除心跳超期的僵尸（RUNNING / PAUSED / STOPPING 且最近心跳早于阈值）。

    旧数据没有 last_heartbeat_at，依次退回 started_at、created_at。
    """
    cutoff = stale_cutoff(now)
    last_seen = func.coalesce(TaskInstance.last_heartbeat_at, TaskInstance.started_at, TaskInstance.created_at)
    return or_(
        TaskInstance.status == S.PENDING,
        and_(TaskInstance.status.in_(list(LIVE_STATUSES)), last_seen >= cutoff),
    )


# ==================== 终态与副作用 ====================

def _default_failure_class(status: TaskStatus, exit_code) -> Optional[str]:
    if status == S.TIMEOUT:
        return "timeout"
    if status == S.FAILED:
        return "exit_code" if exit_code not in (None, 0) else "run_error"
    if status == S.LOST:
        return "heartbeat_lost"
    return None


def finish_run(db, run_id, from_set, to, *, error_message: Optional[str] = None, commit: bool = True,
               **fields) -> bool:
    """转到终态并执行终态副作用（调度 / 爬虫统计、告警事件）。返回是否生效。"""
    to = _as_status(to)
    if error_message:
        fields["error_message"] = error_message
    if to in (S.FAILED, S.TIMEOUT, S.LOST):
        fields.setdefault("failure_class", _default_failure_class(to, fields.get("exit_code")))
    if not transition(db, run_id, from_set, to, commit=commit, **fields):
        return False
    try:
        _after_terminal(db, int(run_id), to, error_message)
    except Exception as e:
        logger.warning(f"[run {run_id}] 终态副作用执行失败: {e}")
        db.rollback()
    return True


def _after_terminal(db, run_id: int, status: TaskStatus, error_message: Optional[str]):
    task = db.query(TaskInstance).filter(TaskInstance.id == run_id).first()
    if not task:
        return
    finished_at = task.finished_at or cn_now()

    # 调度：上次状态与成功 / 失败计数
    if task.schedule_id:
        sched = db.query(Schedule).filter(Schedule.id == task.schedule_id).first()
        if sched:
            sched.last_run_status = status.value
            sched.last_run_at = finished_at
            sched.last_run_task_id = task.id
            if status == S.SUCCESS:
                sched.success_count = (sched.success_count or 0) + 1
            elif status in (S.FAILED, S.TIMEOUT, S.LOST):
                sched.fail_count = (sched.fail_count or 0) + 1
    # 爬虫：上次运行与成功 / 失败计数（原先分散在四个执行器里，各写一份）
    if task.spider_id:
        spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
        if spider:
            spider.last_run_at = cn_now()
            spider.last_run_status = status.value
            if status == S.SUCCESS:
                spider.success_count = (spider.success_count or 0) + 1
            elif status in (S.FAILED, S.TIMEOUT, S.LOST):
                spider.error_count = (spider.error_count or 0) + 1
    db.commit()

    # V3 P4：告警事件源统一为 event_outbox（transition 在同一事务内写入 run.<status>）；
    # 不再有进程内 publish / 全局 ALERT_WEBHOOK_URL 调用点。


def complete_run(
    run_id,
    status: TaskStatus,
    finished_at: Optional[datetime] = None,
    pages_crawled: int = 0,
    items_scraped: int = 0,
    errors_count: int = 0,
    error_message: Optional[str] = None,
    deploy_mode=None,
    container_id: Optional[str] = None,
    logs: Optional[str] = None,
    log_dir=None,
    *,
    exit_code: Optional[int] = None,
    finish_reason: Optional[str] = None,
    failure_class: Optional[str] = None,
    db=None,
) -> bool:
    """执行器 / Agent 回报终态（取代 task_updater.update_task_completion 的实现）。

    - 当前是 STOPPING：无论回报什么终态都记为 CANCELLED（用户已要求停止）；
    - 当前是 PENDING / RUNNING / PAUSED：按回报写入（不合法的组合如 PENDING→SUCCESS 不写）；
    - 已是终态：不覆盖，返回 False。
    统计双写：responses/pages_crawled、items/items_scraped、errors/errors_count。
    """
    status = _as_status(status)
    own = db is None
    db = db or SessionLocal()
    try:
        fields: Dict[str, Any] = {
            "pages_crawled": pages_crawled or 0, "responses": pages_crawled or 0,
            "items_scraped": items_scraped or 0, "items": items_scraped or 0,
            "errors_count": errors_count or 0, "errors": errors_count or 0,
        }
        if finished_at is not None:
            fields["finished_at"] = finished_at
        if deploy_mode:
            fields["deploy_mode"] = deploy_mode
        if container_id:
            fields["container_id"] = container_id
        if exit_code is not None:
            fields["exit_code"] = exit_code
        if finish_reason:
            fields["finish_reason"] = finish_reason[:64]

        updated = False
        if status != S.CANCELLED:
            # 已请求停止：进程因停止而退出，记为 CANCELLED
            updated = finish_run(db, run_id, {S.STOPPING}, S.CANCELLED, **fields)
        if not updated:
            from_set = {s for s in (S.PENDING, S.RUNNING, S.PAUSED, S.STOPPING) if status in ALLOWED[s]}
            extra = dict(fields)
            if failure_class:
                extra["failure_class"] = failure_class
            updated = finish_run(db, run_id, from_set, status, error_message=error_message, **extra)

        if not updated:
            logger.info(f"[run {run_id}] 已是终态，忽略本次回报 {status.value}")
            return False

        if logs and log_dir is not None:
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / f"task_{run_id}.log").write_text(logs, encoding="utf-8")
            except OSError as e:
                logger.warning(f"[run {run_id}] 日志落盘失败: {e}")
        return True
    except InvalidTransition:
        raise
    except Exception as e:
        logger.error(f"[run {run_id}] 写入终态失败: {e}")
        db.rollback()
        return False
    finally:
        if own:
            db.close()


def set_running(run_id, db=None, **fields) -> bool:
    """进程已启动：PENDING → RUNNING（推送式执行器、Agent 领取）。"""
    own = db is None
    db = db or SessionLocal()
    try:
        return transition(db, run_id, {S.PENDING}, S.RUNNING, **fields)
    except Exception as e:
        logger.error(f"[run {run_id}] 写入 RUNNING 失败: {e}")
        db.rollback()
        return False
    finally:
        if own:
            db.close()

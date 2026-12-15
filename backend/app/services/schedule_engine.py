"""
调度引擎（V3 P4，计划 4.3 / 5.5）

设计要点：
- DB 里的 ``schedule.next_fire_at``（UTC naive）是唯一事实来源；不再依赖 APScheduler 内存 job。
  调度进程（``scheduler`` / ``all`` 角色，见 app/worker.py）每 ``SCHEDULER_TICK_INTERVAL_SECONDS`` 秒调用一次
  ``tick()``（触发 + 错过补偿）与 ``retry_tick()``（自动重试）。
- 时区：``schedule.timezone`` 决定 cron / once 的墙上时间；``next_fire_at`` / ``anchor_at`` 存 UTC naive；
  其余既有列（next_run_time / run.scheduled_for / schedule_fire.scheduled_for / 运行时间等）保持仓库原有的
  北京时间 naive 约定，由 ``utc_to_cn_naive`` / ``cn_to_utc_naive`` 转换。
- 触发事务：每轮用 ``SELECT ... FOR UPDATE SKIP LOCKED``（MySQL）选出到期调度；SQLite 退化为进程内锁 +
  条件 UPDATE（CAS：``WHERE id=? AND next_fire_at=? AND enabled=1 AND deleted_at IS NULL``）。CAS 推进
  ``next_fire_at``（原子占槽）与一条 ``outcome=pending`` 的 ``schedule_fire``（占槽标记）**在同一事务提交**；
  随后经 ``run_service.create_run`` 创建运行（它内部会多次提交，且旧执行器路径提交后立即派发，无法并入同一
  事务），成功 / 失败时把这条标记原地改为 ``created`` / ``failed`` / ``skipped_overlap``。进程在两者之间崩溃时，
  ``recover_pending_fires``（每轮 tick 开头执行）把超过 ``SCHEDULE_FIRE_PENDING_STALE_SECONDS`` 的 pending 标记
  补记为 ``created``（运行其实已创建）或 ``failed``（"触发进程中断"），不会丢触发且无痕。
  ``(schedule_id, scheduled_for, attempt)`` 唯一键兜底，多实例并发也只会触发一次。
- 重叠策略：``skip``（默认，同调度 / 同爬虫有活跃运行则跳过）、``queue``（最多排 1 个，已有 PENDING 则跳过）、
  ``allow``（允许并行）。活跃运行排除心跳超期的僵尸（run_state.counted_active_filter）。
- 错过补偿：``next_fire_at`` 超过 ``misfire_grace_seconds`` 或已错过一个周期时，``skip`` 只推进并写
  ``skipped_misfire``；``run_once`` 用原定时刻补触发一次，随后推进到下一个未来时刻。
- 自动重试：默认关闭（爬虫 ``retry_policy.max_attempts=1``）。只处理调度触发（trigger=schedule/retry 且有
  schedule_id / scheduled_for）且进入终态 FAILED / LOST / TIMEOUT 的运行；按爬虫级 ``retry_policy`` 判断
  失败类型（默认 lost / env_error；可选 failed / timeout）、次数上限、退避（线性：第 k 次失败后等待
  backoff_seconds × k 秒，k 为当前 attempt）、同一槽位下一个 attempt 尚不存在、下一次触发时刻未到。
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError

from app.core.database import SessionLocal
from app.core.time_utils import CN_TZ, cn_now, cn_to_utc_naive, utc_now, utc_to_cn_naive
from app.models import (
    Schedule, ScheduleFire, ScheduleType, Spider, TaskInstance, TaskStatus, User,
)

logger = logging.getLogger(__name__)

DEFAULT_TZ = "Asia/Shanghai"
DEFAULT_MISFIRE_GRACE_SECONDS = 3600

OVERLAP_POLICIES = ("skip", "queue", "allow")
MISFIRE_POLICIES = ("skip", "run_once")
REVISION_POLICIES = ("follow_current", "pinned")
RETRY_CONDITIONS = ("lost", "env_error", "failed", "timeout")
DEFAULT_RETRY_ON = ("lost", "env_error")
DEFAULT_BACKOFF_SECONDS = 60
RETRY_MAX_ATTEMPTS_LIMIT = 50
MAX_TICK_BATCH = 100
# 占槽标记：与 next_fire_at 推进同一事务写入，创建运行后原地改为最终结果（见模块说明）
FIRE_PENDING = "pending"

_TICK_LOCK = threading.Lock()
_RETRY_LOCK = threading.Lock()


class RetryPolicyError(ValueError):
    """spider.retry_policy 结构不合法"""


# ==================== 校验与工具 ====================

def normalize_retry_policy(value: Any) -> Optional[dict]:
    """校验并规范化爬虫级重试策略。None 原样返回；非法抛 RetryPolicyError。

    结构：{"max_attempts": 1, "backoff_seconds": 60, "retry_on": ["lost", "env_error"]}
    默认 max_attempts=1（不重试）。
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RetryPolicyError("retry_policy 必须是对象")
    unknown = set(value) - {"max_attempts", "backoff_seconds", "retry_on"}
    if unknown:
        raise RetryPolicyError(f"retry_policy 不支持的字段：{', '.join(sorted(map(str, unknown)))}")
    max_attempts = value.get("max_attempts", 1)
    if isinstance(max_attempts, bool):
        raise RetryPolicyError("retry_policy.max_attempts 必须是整数")
    try:
        max_attempts = int(max_attempts)
    except (TypeError, ValueError):
        raise RetryPolicyError("retry_policy.max_attempts 必须是整数")
    if max_attempts < 1 or max_attempts > RETRY_MAX_ATTEMPTS_LIMIT:
        raise RetryPolicyError(f"retry_policy.max_attempts 必须在 1..{RETRY_MAX_ATTEMPTS_LIMIT} 之间")

    backoff = value.get("backoff_seconds", DEFAULT_BACKOFF_SECONDS)
    if isinstance(backoff, bool):
        raise RetryPolicyError("retry_policy.backoff_seconds 必须是整数")
    try:
        backoff = int(backoff)
    except (TypeError, ValueError):
        raise RetryPolicyError("retry_policy.backoff_seconds 必须是整数")
    if backoff < 0 or backoff > 30 * 86400:
        raise RetryPolicyError("retry_policy.backoff_seconds 超出范围（0..2592000）")

    retry_on = value.get("retry_on", list(DEFAULT_RETRY_ON))
    if not isinstance(retry_on, (list, tuple)):
        raise RetryPolicyError("retry_policy.retry_on 必须是数组")
    normalized: List[str] = []
    for item in retry_on:
        if not isinstance(item, str) or item not in RETRY_CONDITIONS:
            raise RetryPolicyError(
                f"retry_policy.retry_on 只能包含 {', '.join(RETRY_CONDITIONS)}：{item!r}")
        if item not in normalized:
            normalized.append(item)
    return {"max_attempts": max_attempts, "backoff_seconds": backoff, "retry_on": normalized}


def retry_categories(run: TaskInstance) -> set:
    """一次失败运行命中的重试条件类别（lost / env_error / failed / timeout）"""
    status = run.status.value if hasattr(run.status, "value") else str(run.status)
    cats = set()
    if status == TaskStatus.LOST.value:
        cats.add("lost")
    elif status == TaskStatus.TIMEOUT.value:
        cats.add("timeout")
    elif status == TaskStatus.FAILED.value:
        cats.add("failed")
    fc = (run.failure_class or "").strip().lower()
    fr = (run.finish_reason or "").strip().lower()
    if fc == "env_error" or fr == "env_error":
        cats.add("env_error")
    if fc in ("heartbeat_lost", "server_lost", "stop_unconfirmed", "lost"):
        cats.add("lost")
    if fc == "timeout":
        cats.add("timeout")
    return cats


def schedule_timezone(schedule: Schedule) -> ZoneInfo:
    name = schedule.timezone or DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except Exception:
        logger.warning(f"调度 {getattr(schedule, 'id', '?')} 时区非法: {name}，回退到 {DEFAULT_TZ}")
        return ZoneInfo(DEFAULT_TZ)


def _as_utc_naive(value: Optional[datetime]) -> Optional[datetime]:
    """把输入时间规范成 UTC naive（带时区 → 转 UTC；naive 视为 UTC，即 next_fire_at 的约定）"""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _type_value(schedule: Schedule) -> str:
    st = schedule.schedule_type
    return st.value if hasattr(st, "value") else str(st)


def interval_anchor_utc(schedule: Schedule) -> datetime:
    """间隔调度的锚点（UTC naive）：anchor_at → created_at（北京时间转 UTC）→ 当前时间"""
    if getattr(schedule, "anchor_at", None) is not None:
        return _as_utc_naive(schedule.anchor_at)
    if getattr(schedule, "created_at", None) is not None:
        return cn_to_utc_naive(schedule.created_at)
    return utc_now()


def compute_next_fire(schedule: Schedule, after: Optional[datetime]) -> Optional[datetime]:
    """计算严格晚于 ``after`` 的下一次触发时刻（UTC naive）。

    - cron：APScheduler ``CronTrigger.from_crontab(cron_expr, timezone=schedule.timezone)``；
    - interval：锚点 + k × 间隔，相位只由 anchor_at 决定（不随重启 / 编辑漂移）；
    - once：run_at（库内北京时间 naive）晚于 after 时返回，否则 None。
    after 可为 UTC naive、带时区时间或 None（= 现在）。非法配置返回 None。
    """
    after_utc = _as_utc_naive(after) or utc_now()
    stype = _type_value(schedule)
    if stype == ScheduleType.CRON.value:
        expr = (schedule.cron_expr or "").strip()
        if not expr:
            return None
        try:
            trigger = CronTrigger.from_crontab(expr, timezone=schedule_timezone(schedule))
        except Exception as e:
            logger.warning(f"调度 {getattr(schedule, 'id', '?')} cron 表达式非法: {expr} ({e})")
            return None
        after_aware = after_utc.replace(tzinfo=timezone.utc)
        nxt = trigger.get_next_fire_time(after_aware, after_aware)
        if nxt is None:
            return None
        return nxt.astimezone(timezone.utc).replace(tzinfo=None)
    if stype == ScheduleType.INTERVAL.value:
        try:
            seconds = int(schedule.interval_seconds or 60)
        except (TypeError, ValueError):
            return None
        if seconds <= 0:
            return None
        anchor = interval_anchor_utc(schedule)
        if anchor > after_utc:
            return anchor
        delta = (after_utc - anchor).total_seconds()
        steps = int(delta // seconds) + 1
        candidate = anchor + timedelta(seconds=steps * seconds)
        while candidate <= after_utc:
            candidate += timedelta(seconds=seconds)
        return candidate
    if stype == ScheduleType.ONCE.value:
        run_at = getattr(schedule, "run_at", None)
        if run_at is None:
            return None
        run_utc = cn_to_utc_naive(run_at)
        return run_utc if run_utc > after_utc else None
    return None


def sync_next_fields(schedule: Schedule, next_fire_at: Optional[datetime]) -> None:
    """同步 next_fire_at（UTC naive）与旧的 next_run_time（北京时间 naive，兼容列）"""
    schedule.next_fire_at = next_fire_at
    schedule.next_run_time = utc_to_cn_naive(next_fire_at) if next_fire_at is not None else None


def _is_misfire(schedule: Schedule, slot_utc: datetime, now_utc: datetime) -> bool:
    """是否错过补偿：超过宽限期，或已错过下一个周期"""
    grace = schedule.misfire_grace_seconds
    if grace is None:
        grace = DEFAULT_MISFIRE_GRACE_SECONDS
    try:
        grace = max(0, int(grace))
    except (TypeError, ValueError):
        grace = DEFAULT_MISFIRE_GRACE_SECONDS
    if (now_utc - slot_utc).total_seconds() > grace:
        return True
    next_slot = compute_next_fire(schedule, slot_utc)
    return next_slot is not None and next_slot <= now_utc


def _overlap_blocked(db, schedule: Schedule, now_utc: Optional[datetime] = None,
                     include_spider: bool = True) -> Tuple[bool, Optional[str]]:
    """按 overlap_policy 判断是否拦截：返回 (blocked, reason)。活跃运行排除心跳超期僵尸。

    include_spider=True（周期触发）：同调度或同爬虫有活跃运行都算重叠；
    include_spider=False（run-now 立即执行）：只检查同调度的活跃运行（保持手动触发语义）。
    """
    from app.services import run_state

    policy = schedule.overlap_policy or "skip"
    if policy == "allow":
        return False, None
    now_cn = utc_to_cn_naive(now_utc or utc_now())
    cond = TaskInstance.schedule_id == schedule.id
    if include_spider and schedule.spider_id is not None:
        cond = or_(cond, TaskInstance.spider_id == schedule.spider_id)
    active_q = db.query(TaskInstance.id).filter(cond, run_state.counted_active_filter(now_cn))
    active_count = active_q.count()
    if active_count == 0:
        return False, None
    if policy == "queue":
        queued = active_q.filter(TaskInstance.status == TaskStatus.PENDING).count()
        if queued >= 1:
            return True, f"并发守卫（重叠策略 queue）：已有 {queued} 个排队中的运行"
        return False, None
    # skip（默认）或非法值按 skip 处理
    return True, f"并发守卫（重叠策略 skip）：同调度 / 同爬虫有 {active_count} 个活跃运行"


def _looks_like_overlap_error(exc: Exception) -> bool:
    text = str(exc) or exc.__class__.__name__
    return "并发守卫" in text or "重叠" in text


def claim_slot(db, schedule_id: int, old_next_fire: Optional[datetime], updates: Dict[str, Any]) -> bool:
    """条件 UPDATE（CAS）占用到期槽位：只有 next_fire_at 仍等于 old 时推进成功。

    多实例并发 tick 时只有一个实例能拿到 rowcount=1；SQLite 上同样依赖这条条件 UPDATE 防重复。
    """
    values = dict(updates)
    stmt = (
        update(Schedule)
        .where(
            Schedule.id == schedule_id,
            Schedule.enabled == True,  # noqa: E712
            Schedule.deleted_at.is_(None),
            Schedule.next_fire_at == old_next_fire if old_next_fire is not None
            else Schedule.next_fire_at.is_(None),
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    res = db.execute(stmt)
    return bool(res.rowcount)


def _add_fire(db, schedule_id: int, scheduled_for_cn: Optional[datetime], outcome: str,
              *, attempt: Optional[int] = None, run_id: Optional[int] = None,
              message: Optional[str] = None) -> ScheduleFire:
    fire = ScheduleFire(
        schedule_id=schedule_id,
        scheduled_for=scheduled_for_cn,
        outcome=outcome,
        attempt=attempt,
        run_id=run_id,
        message=(message[:2000] if message else None),
        created_at=cn_now(),
    )
    db.add(fire)
    return fire


def _set_fire(db, fire_id: int, outcome: str, *, run_id: Optional[int] = None,
              message: Optional[str] = None, only_pending: bool = False) -> bool:
    """把占槽标记（pending）原地改为最终结果；only_pending=True 时只改仍为 pending 的行（回收用）。"""
    values: Dict[str, Any] = {"outcome": outcome}
    if run_id is not None:
        values["run_id"] = run_id
    if message is not None:
        values["message"] = message[:2000]
    stmt = update(ScheduleFire).where(ScheduleFire.id == fire_id)
    if only_pending:
        stmt = stmt.where(ScheduleFire.outcome == FIRE_PENDING)
    res = db.execute(stmt.values(**values).execution_options(synchronize_session=False))
    return bool(res.rowcount)


def _slot_run_id(db, schedule_id: int, scheduled_for_cn: Optional[datetime], attempt: int = 1) -> Optional[int]:
    """该槽位（schedule_id, scheduled_for, attempt）已创建的运行 ID（唯一键保证至多一个）"""
    if scheduled_for_cn is None:
        return None
    row = db.query(TaskInstance.id).filter(
        TaskInstance.schedule_id == schedule_id,
        TaskInstance.scheduled_for == scheduled_for_cn,
        TaskInstance.attempt == attempt,
    ).first()
    return int(row[0]) if row else None


def recover_pending_fires(now: Optional[datetime] = None, db=None,
                          stale_seconds: Optional[int] = None) -> List[dict]:
    """补记中断的触发：outcome=pending 且早于阈值的占槽标记。

    槽位已有运行 → 改为 created（运行已创建，只是结果没来得及写）；否则 → failed（"触发进程中断"），
    并把调度 last_run_status 记为 failed。条件 UPDATE（仍为 pending 才改），多实例并发安全。
    now 为 UTC（naive 视为 UTC）；返回补记列表。"""
    from app.core.config import settings

    stale = int(stale_seconds if stale_seconds is not None
                else getattr(settings, "SCHEDULE_FIRE_PENDING_STALE_SECONDS", 900) or 900)
    now_cn = utc_to_cn_naive(_as_utc_naive(now) or utc_now())
    cutoff = now_cn - timedelta(seconds=max(0, stale))
    own = db is None
    db = db or SessionLocal()
    out: List[dict] = []
    try:
        rows = (db.query(ScheduleFire)
                .filter(ScheduleFire.outcome == FIRE_PENDING, ScheduleFire.created_at < cutoff)
                .order_by(ScheduleFire.id).limit(MAX_TICK_BATCH).all())
        for fire in rows:
            run_id = _slot_run_id(db, fire.schedule_id, fire.scheduled_for, fire.attempt or 1)
            if run_id is not None:
                note = "（补记：运行已创建，触发进程在写结果前中断）"
                if _set_fire(db, fire.id, "created", run_id=run_id,
                             message=((fire.message or "") + note), only_pending=True):
                    out.append({"fire_id": fire.id, "schedule_id": fire.schedule_id, "outcome": "created",
                                "run_id": run_id})
            else:
                msg = (f"触发进程中断：槽位 {fire.scheduled_for} 已占用（next_fire_at 已推进）但运行未创建，"
                       f"超过 {stale} 秒未完成，补记为失败")
                if _set_fire(db, fire.id, "failed", message=msg, only_pending=True):
                    db.execute(update(Schedule).where(Schedule.id == fire.schedule_id)
                               .values(last_run_status="failed")
                               .execution_options(synchronize_session=False))
                    out.append({"fire_id": fire.id, "schedule_id": fire.schedule_id, "outcome": "failed"})
                    logger.warning(f"调度 {fire.schedule_id} {msg}")
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()
    return out


def _schedule_params(schedule: Schedule) -> Tuple[Optional[dict], Optional[dict], Optional[dict], Optional[str]]:
    """调度层参数 (spider_args, settings, env, legacy_args)，兼容旧的 retry_strategy / spider.schedule_config"""
    from app.services.run_params import schedule_effective_params

    sched_spider_args, sched_settings, sched_env = schedule_effective_params(schedule)
    legacy_cfg = schedule.retry_strategy if isinstance(schedule.retry_strategy, dict) else {}
    legacy_args = legacy_cfg.get("args")
    if not any((sched_spider_args, sched_settings, sched_env, legacy_args)):
        spider = schedule.spider if getattr(schedule, "spider", None) is not None else None
        spider_cfg = (spider.schedule_config if spider is not None else None) or {}
        if isinstance(spider_cfg, dict):
            if isinstance(spider_cfg.get("spider_args"), dict):
                sched_spider_args = spider_cfg.get("spider_args")
            if isinstance(spider_cfg.get("settings"), dict):
                sched_settings = spider_cfg.get("settings")
            if isinstance(spider_cfg.get("env"), dict):
                sched_env = spider_cfg.get("env")
            legacy_args = spider_cfg.get("args")
    return (
        sched_spider_args if isinstance(sched_spider_args, dict) else None,
        sched_settings if isinstance(sched_settings, dict) else None,
        sched_env if isinstance(sched_env, dict) else None,
        legacy_args,
    )


def create_scheduled_run(db, schedule: Schedule, slot_utc: Optional[datetime], *,
                         attempt: int = 1, trigger: str = "schedule",
                         retry_of_run_id: Optional[int] = None,
                         scheduled_for_cn: Optional[datetime] = None,
                         revision_id: Optional[int] = None) -> dict:
    """经 run_service.create_run 创建一次调度触发的运行（合并参数与 target）"""
    from app.services.run_service import create_run

    sched_spider_args, sched_settings, sched_env, legacy_args = _schedule_params(schedule)
    if scheduled_for_cn is None and slot_utc is not None:
        scheduled_for_cn = utc_to_cn_naive(slot_utc)
    actor = None
    if schedule.created_by:
        actor = db.query(User).get(schedule.created_by)
    return create_run(
        db,
        spider_id=schedule.spider_id,
        target=schedule.target,
        node_id=schedule.node_id,
        schedule_id=schedule.id,
        scheduled_for=scheduled_for_cn,
        legacy_args=legacy_args,
        env=sched_env,
        settings=sched_settings,
        spider_args=sched_spider_args,
        timeout_seconds=schedule.timeout_seconds,
        actor=actor,
        trigger=trigger,
        retry_of_run_id=retry_of_run_id,
        attempt=attempt,
        revision_id=revision_id,
        mode=getattr(schedule, "mode", None) or "standalone",
        worker_count=getattr(schedule, "worker_count", None) or 1,
    )


def _update_schedule_run_stats(db, schedule_id: int, run_id: Optional[int],
                               status: str = "running") -> None:
    db.execute(
        update(Schedule)
        .where(Schedule.id == schedule_id)
        .values(
            last_run_at=cn_now(),
            last_run_status=status,
            last_run_task_id=run_id,
            # run_count 等累加列已停止写入（多实例下会计错）：读接口从运行表聚合（services/run_counts.py）
        )
        .execution_options(synchronize_session=False)
    )


# ==================== tick：触发 + 错过补偿 ====================

def _process_due_schedule(db, schedule_id: int, now_utc: datetime, out: dict) -> None:
    db.expire_all()
    schedule = db.query(Schedule).get(schedule_id)
    if schedule is None or schedule.deleted_at is not None or not schedule.enabled:
        return
    if schedule.next_fire_at is None or schedule.next_fire_at > now_utc:
        return

    slot_utc = schedule.next_fire_at
    slot_cn = utc_to_cn_naive(slot_utc)
    misfire = _is_misfire(schedule, slot_utc, now_utc)
    misfire_policy = schedule.misfire_policy or "skip"
    is_once = schedule.schedule_type == ScheduleType.ONCE

    # 错过补偿：skip —— 只把 next_fire_at 推进到下一个未来时刻并记录 skipped_misfire
    if misfire and misfire_policy != "run_once":
        new_next = compute_next_fire(schedule, now_utc)
        updates: Dict[str, Any] = {
            "next_fire_at": new_next,
            "next_run_time": utc_to_cn_naive(new_next) if new_next is not None else None,
            "last_run_status": "skipped",
        }
        if is_once:
            updates["enabled"] = False
        if not claim_slot(db, schedule_id, slot_utc, updates):
            db.rollback()
            return
        reason = (f"错过调度（misfire_policy=skip）：原定 {slot_cn}，已超过宽限期 / 周期，"
                  f"跳过并推进到 {utc_to_cn_naive(new_next) if new_next else '无'}")
        _add_fire(db, schedule_id, slot_cn, "skipped_misfire", attempt=None, message=reason)
        db.commit()
        out["skipped_misfire"].append({"schedule_id": schedule_id, "scheduled_for": slot_cn, "next": new_next})
        logger.warning(f"调度 {schedule_id} {reason}")
        return

    # 正常触发或 run_once 补跑
    if misfire:
        new_next = compute_next_fire(schedule, now_utc)
        fire_note = f"错过补偿（misfire_policy=run_once）补跑原定 {slot_cn}"
    else:
        new_next = compute_next_fire(schedule, slot_utc)
        fire_note = None

    updates = {
        "next_fire_at": new_next,
        "next_run_time": utc_to_cn_naive(new_next) if new_next is not None else None,
    }
    if is_once:
        updates["enabled"] = False

    blocked, reason = _overlap_blocked(db, schedule, now_utc)
    if blocked:
        updates["last_run_status"] = "skipped"
        if not claim_slot(db, schedule_id, slot_utc, updates):
            db.rollback()
            return
        _add_fire(db, schedule_id, slot_cn, "skipped_overlap", attempt=1, message=reason)
        db.commit()
        out["skipped_overlap"].append({"schedule_id": schedule_id, "scheduled_for": slot_cn,
                                       "message": reason})
        logger.warning(f"调度 {schedule_id} 触发被拦截: {reason}")
        return

    if not claim_slot(db, schedule_id, slot_utc, updates):
        db.rollback()
        return
    # 原子占槽 + 占槽标记同一事务提交：next_fire_at 已推进（其他实例不会再选到该槽位），
    # 同时留下 pending 记录；之后无论创建运行成功、失败还是进程崩溃，都有据可查（崩溃由 recover_pending_fires 补记）
    marker = _add_fire(db, schedule_id, slot_cn, FIRE_PENDING, attempt=1, message=fire_note)
    db.commit()
    fire_id = marker.id

    db.expire_all()
    fresh = db.query(Schedule).get(schedule_id)
    if fresh is None:
        return
    try:
        result = create_scheduled_run(db, fresh, slot_utc, attempt=1, trigger="schedule")
    except Exception as e:
        db.rollback()
        message = str(e) or e.__class__.__name__
        # create_run 内部多次提交：运行可能已落库后才抛异常 → 按已创建记
        existing = None
        try:
            existing = _slot_run_id(db, schedule_id, slot_cn, 1)
        except Exception:  # pragma: no cover
            db.rollback()
        if existing is not None:
            result = {"run_id": existing}
            logger.warning(f"调度 {schedule_id} 创建运行时异常，但运行 {existing} 已创建: {message}")
        else:
            overlap = _looks_like_overlap_error(e)
            try:
                db.execute(update(Schedule).where(Schedule.id == schedule_id)
                           .values(last_run_status="skipped" if overlap else "failed")
                           .execution_options(synchronize_session=False))
                _set_fire(db, fire_id, "skipped_overlap" if overlap else "failed", message=message)
                db.commit()
            except Exception as fire_err:  # pragma: no cover
                db.rollback()
                logger.warning(f"写调度触发记录失败 schedule={schedule_id}: {fire_err}")
            logger.error(f"调度 {schedule_id} 触发失败: {message}",
                         exc_info=not isinstance(e, (ValueError,)))
            key = "skipped_overlap" if overlap else "failed"
            out[key].append({"schedule_id": schedule_id, "scheduled_for": slot_cn, "message": message})
            return

    run_id = result.get("run_id") or result.get("task_id")
    try:
        _update_schedule_run_stats(db, schedule_id, run_id, "running")
        _set_fire(db, fire_id, "created", run_id=run_id)
        db.commit()
    except Exception as e:  # pragma: no cover
        db.rollback()
        logger.warning(f"写调度触发记录失败 schedule={schedule_id}（pending 标记将由回收补记）: {e}")
    out["created"].append({"schedule_id": schedule_id, "run_id": run_id,
                           "scheduled_for": slot_cn, "misfire": misfire})
    logger.info(f"调度 {schedule_id} 触发成功: run={run_id} slot={slot_cn}"
                + ("（错过补偿补跑）" if misfire else ""))


def tick(now: Optional[datetime] = None, db=None) -> Dict[str, list]:
    """调度引擎一轮：选出 next_fire_at <= now 的启用调度并处理（触发 / 重叠 / 错过 / 失败）。

    返回 {"created": [...], "skipped_overlap": [...], "skipped_misfire": [...], "failed": [...],
    "recovered": [...]}（recovered：本轮补记的中断触发，见 recover_pending_fires）。
    """
    now_utc = _as_utc_naive(now) or utc_now()
    out: Dict[str, list] = {"created": [], "skipped_overlap": [], "skipped_misfire": [], "failed": [],
                            "recovered": []}
    with _TICK_LOCK:
        own = db is None
        db = db or SessionLocal()
        try:
            try:
                out["recovered"] = recover_pending_fires(now_utc, db=db)
            except Exception as e:
                logger.warning(f"补记中断的调度触发失败: {e}")
            q = db.query(Schedule.id).filter(
                Schedule.enabled == True,  # noqa: E712
                Schedule.deleted_at.is_(None),
                Schedule.next_fire_at.isnot(None),
                Schedule.next_fire_at <= now_utc,
            )
            if db.bind.dialect.name == "mysql":
                q = q.with_for_update(skip_locked=True)
            due_ids = [sid for (sid,) in q.order_by(Schedule.next_fire_at.asc(), Schedule.id.asc())
                       .limit(MAX_TICK_BATCH).all()]
            db.commit()  # 释放 MySQL 行锁；后续 CAS 保证并发安全
            for sid in due_ids:
                try:
                    _process_due_schedule(db, sid, now_utc, out)
                except Exception as e:
                    db.rollback()
                    logger.error(f"处理到期调度 {sid} 异常: {e}", exc_info=True)
                    out["failed"].append({"schedule_id": sid, "message": str(e)})
        finally:
            if own:
                db.close()
    return out


# ==================== run_now / 兼容直接触发 ====================

def run_now(schedule_id: int, db=None, *, ignore_enabled: bool = True) -> dict:
    """立即执行一次（不改变周期 / 不经过 next_fire_at；忽略 enabled；不占周期槽位）。

    返回 {"ok": bool, "task_id"?, "run_id"?, "mode"?, "reason"?, "blocked"?}。
    """
    own = db is None
    db = db or SessionLocal()
    try:
        schedule = db.query(Schedule).get(schedule_id)
        if schedule is None:
            return {"ok": False, "reason": "调度不存在", "blocked": False}
        if schedule.deleted_at is not None:
            return {"ok": False, "reason": "调度已删除", "blocked": False}
        if not ignore_enabled and not schedule.enabled:
            return {"ok": False, "reason": "调度已停用", "blocked": False}

        now_utc = utc_now()
        blocked, reason = _overlap_blocked(db, schedule, now_utc, include_spider=False)
        if blocked:
            _add_fire(db, schedule_id, None, "skipped_overlap", attempt=None, message=reason)
            db.commit()
            logger.warning(f"调度 {schedule_id} 立即执行被拦截: {reason}")
            return {"ok": False, "reason": reason, "blocked": True}

        try:
            result = create_scheduled_run(db, schedule, None, attempt=1, trigger="schedule",
                                          scheduled_for_cn=None)
        except Exception as e:
            db.rollback()
            overlap = _looks_like_overlap_error(e)
            message = str(e) or e.__class__.__name__
            try:
                db.execute(update(Schedule).where(Schedule.id == schedule_id)
                           .values(last_run_status="skipped" if overlap else "failed")
                           .execution_options(synchronize_session=False))
                _add_fire(db, schedule_id, None, "skipped_overlap" if overlap else "failed",
                          attempt=None, message=message)
                db.commit()
            except Exception as fire_err:  # pragma: no cover
                db.rollback()
                logger.warning(f"写调度触发记录失败 schedule={schedule_id}: {fire_err}")
            logger.error(f"调度 {schedule_id} 立即执行失败: {message}",
                         exc_info=not isinstance(e, ValueError))
            return {"ok": False, "reason": message, "blocked": overlap}

        run_id = result.get("run_id") or result.get("task_id")
        try:
            _update_schedule_run_stats(db, schedule_id, run_id, "running")
            _add_fire(db, schedule_id, None, "created", attempt=None, run_id=run_id)
            db.commit()
        except Exception as e:  # pragma: no cover
            db.rollback()
            logger.warning(f"写调度触发记录失败 schedule={schedule_id}: {e}")
        logger.info(f"调度 {schedule_id} 立即执行成功: run={run_id}")
        return {"ok": True, "task_id": run_id, "run_id": run_id, "mode": result.get("mode")}
    finally:
        if own:
            db.close()


def fire_direct(schedule_id: int, expected_run_at: Optional[datetime] = None,
                db=None, *, ignore_enabled: bool = False) -> dict:
    """兼容旧内部接口：直接创建一次运行并占 ``expected_run_at`` 槽位（不推进 next_fire_at）。

    expected_run_at 按北京时间 naive 落库（与既有 run.scheduled_for 约定一致）；
    为 None 时按当前北京时间占位（旧 ``_fire_schedule`` 行为）。
    """
    own = db is None
    db = db or SessionLocal()
    try:
        schedule = db.query(Schedule).get(schedule_id)
        if schedule is None:
            return {"ok": False, "reason": "调度不存在", "blocked": False}
        if not ignore_enabled and not schedule.enabled:
            return {"ok": False, "reason": "调度已停用", "blocked": False}
        slot_cn = expected_run_at if expected_run_at is not None else cn_now()
        if expected_run_at is not None and expected_run_at.tzinfo is not None:
            slot_cn = utc_to_cn_naive(expected_run_at) if expected_run_at.tzinfo == timezone.utc \
                else expected_run_at.astimezone(CN_TZ).replace(tzinfo=None)
        blocked, reason = _overlap_blocked(db, schedule, utc_now(), include_spider=False)
        if blocked:
            _add_fire(db, schedule_id, slot_cn, "skipped_overlap", attempt=None, message=reason)
            db.commit()
            return {"ok": False, "reason": reason, "blocked": True}
        try:
            result = create_scheduled_run(db, schedule, None, attempt=1, trigger="schedule",
                                          scheduled_for_cn=slot_cn)
        except Exception as e:
            db.rollback()
            overlap = _looks_like_overlap_error(e)
            message = str(e) or e.__class__.__name__
            try:
                db.execute(update(Schedule).where(Schedule.id == schedule_id)
                           .values(last_run_status="skipped" if overlap else "failed")
                           .execution_options(synchronize_session=False))
                _add_fire(db, schedule_id, slot_cn, "skipped_overlap" if overlap else "failed",
                          attempt=None, message=message)
                db.commit()
            except Exception:
                db.rollback()
            return {"ok": False, "reason": message, "blocked": overlap}
        run_id = result.get("run_id") or result.get("task_id")
        try:
            _update_schedule_run_stats(db, schedule_id, run_id, "running")
            _add_fire(db, schedule_id, slot_cn, "created", attempt=None, run_id=run_id)
            db.commit()
        except Exception as e:  # pragma: no cover
            db.rollback()
            logger.warning(f"写调度触发记录失败 schedule={schedule_id}: {e}")
        return {"ok": True, "task_id": run_id, "run_id": run_id, "mode": result.get("mode")}
    finally:
        if own:
            db.close()


# ==================== 自动重试 ====================

def _retry_skipped_fire(db, schedule_id: int, scheduled_for: Optional[datetime], attempt: int,
                        message: str) -> bool:
    """写一条 skipped_retry（同一 (schedule_id, scheduled_for, attempt) 只写一次）"""
    if scheduled_for is not None:
        exists = db.query(ScheduleFire.id).filter(
            ScheduleFire.schedule_id == schedule_id,
            ScheduleFire.scheduled_for == scheduled_for,
            ScheduleFire.attempt == attempt,
            ScheduleFire.outcome == "skipped_retry",
        ).first()
        if exists:
            return False
    _add_fire(db, schedule_id, scheduled_for, "skipped_retry", attempt=attempt, message=message)
    return True


def _process_retry_candidate(db, run_id: int, now_utc: datetime, out: dict) -> None:
    from app.services.run_service import create_run, run_target_of

    db.expire_all()
    run = db.query(TaskInstance).get(run_id)
    if run is None or run.status not in (TaskStatus.FAILED, TaskStatus.LOST, TaskStatus.TIMEOUT):
        return
    if not run.schedule_id or run.scheduled_for is None:
        return
    schedule = db.query(Schedule).get(run.schedule_id)
    if schedule is None:
        return

    def abandon(reason: str):
        try:
            if _retry_skipped_fire(db, schedule.id, run.scheduled_for, (run.attempt or 1) + 1, reason):
                db.commit()
                out["skipped_retry"].append({"run_id": run.id, "schedule_id": schedule.id,
                                             "attempt": (run.attempt or 1) + 1, "message": reason})
        except Exception:
            db.rollback()

    if schedule.deleted_at is not None or not schedule.enabled:
        abandon("调度已停用 / 删除，放弃剩余自动重试")
        return
    spider_id = run.spider_id or schedule.spider_id
    spider = db.query(Spider).get(spider_id) if spider_id else None
    if spider is None:
        abandon("爬虫不存在，放弃剩余自动重试")
        return
    try:
        policy = normalize_retry_policy(spider.retry_policy)
    except RetryPolicyError as e:
        logger.warning(f"爬虫 {spider.id} retry_policy 非法，跳过自动重试: {e}")
        return
    if not policy:
        return
    max_attempts = policy["max_attempts"]
    if max_attempts <= 1:
        return
    attempt = int(run.attempt or 1)
    if attempt >= max_attempts:
        return
    cats = retry_categories(run)
    if not (cats & set(policy["retry_on"])):
        return
    next_attempt = attempt + 1

    # 下一次触发时刻已到 → 放弃剩余重试
    if schedule.next_fire_at is not None and schedule.next_fire_at <= now_utc:
        abandon(f"下一次触发时刻 {utc_to_cn_naive(schedule.next_fire_at)} 已到，放弃剩余自动重试")
        return

    # 同一槽位该 attempt 已存在（唯一键防重）
    exists = db.query(TaskInstance.id).filter(
        TaskInstance.schedule_id == schedule.id,
        TaskInstance.scheduled_for == run.scheduled_for,
        TaskInstance.attempt == next_attempt,
    ).first()
    if exists is not None:
        return

    # 退避：线性，第 k 次失败后等待 backoff_seconds × k 秒（k = 当前 attempt）
    backoff = int(policy["backoff_seconds"])
    finished_cn = run.finished_at or run.created_at or cn_now()
    finished_utc = cn_to_utc_naive(finished_cn)
    elapsed = (now_utc - finished_utc).total_seconds()
    required = backoff * attempt
    if elapsed < required:
        return

    actor = None
    if schedule.created_by:
        actor = db.query(User).get(schedule.created_by)
    try:
        result = create_run(
            db,
            spider_id=spider.id,
            target=run_target_of(run),
            schedule_id=schedule.id,
            scheduled_for=run.scheduled_for,
            settings=run.settings if isinstance(run.settings, dict) else None,
            spider_args=run.spider_args if isinstance(run.spider_args, dict) else None,
            env=run.env if isinstance(run.env, dict) else None,
            legacy_args=run.legacy_args,
            timeout_seconds=run.timeout_seconds,
            memory_limit=run.memory_limit,
            cpu_limit=run.cpu_limit,
            actor=actor,
            trigger="retry",
            retry_of_run_id=run.id,
            attempt=next_attempt,
            revision_id=run.revision_id,
            mode=(run.distribution_mode or "standalone"),
            worker_count=run.worker_count or 1,
            cluster_connection_id=run.cluster_connection_id,
            project_name=run.project_name,
        )
    except IntegrityError:
        db.rollback()
        return  # 并发下另一个实例 / 手动重试已占用该槽位
    except Exception as e:
        db.rollback()
        message = str(e) or e.__class__.__name__
        try:
            _add_fire(db, schedule.id, run.scheduled_for, "failed", attempt=next_attempt,
                      message=f"自动重试创建失败: {message}")
            db.commit()
        except Exception:
            db.rollback()
        out["failed"].append({"run_id": run.id, "schedule_id": schedule.id,
                              "attempt": next_attempt, "message": message})
        logger.error(f"自动重试 {run.id} 失败: {message}")
        return

    new_run_id = result.get("run_id") or result.get("task_id")
    try:
        _add_fire(db, schedule.id, run.scheduled_for, "retry", attempt=next_attempt,
                  run_id=new_run_id,
                  message=f"自动重试 {attempt}→{next_attempt}（{','.join(sorted(cats))}）")
        db.commit()
    except Exception as e:  # pragma: no cover
        db.rollback()
        logger.warning(f"写自动重试触发记录失败 schedule={schedule.id}: {e}")
    out["created"].append({"run_id": run.id, "new_run_id": new_run_id, "schedule_id": schedule.id,
                           "attempt": next_attempt, "scheduled_for": run.scheduled_for})
    logger.info(f"调度 {schedule.id} 自动重试 run={run.id} → run={new_run_id} attempt={next_attempt}")


def retry_tick(now: Optional[datetime] = None, db=None) -> Dict[str, list]:
    """自动重试一轮：找出调度触发的终态失败运行，按爬虫 retry_policy 创建下一次尝试。

    崩溃语义：重试不推进 next_fire_at、不消耗周期槽位，幂等由运行唯一键（schedule_id, scheduled_for, attempt）
    保证——创建前崩溃，下一轮会重新判断并创建；创建后、写 retry 记录前崩溃，运行已存在（下一轮按唯一键跳过），
    只缺一条 schedule_fire 记录，不会丢失或重复重试，因此不需要占槽标记。

    返回 {"created": [...], "skipped_retry": [...], "failed": [...]}。
    """
    now_utc = _as_utc_naive(now) or utc_now()
    out: Dict[str, list] = {"created": [], "skipped_retry": [], "failed": []}
    with _RETRY_LOCK:
        own = db is None
        db = db or SessionLocal()
        try:
            run_ids = [rid for (rid,) in db.query(TaskInstance.id).filter(
                TaskInstance.schedule_id.isnot(None),
                TaskInstance.scheduled_for.isnot(None),
                TaskInstance.trigger.in_(("schedule", "retry")),
                TaskInstance.status.in_((TaskStatus.FAILED, TaskStatus.LOST, TaskStatus.TIMEOUT)),
                TaskInstance.finished_at.isnot(None),
            ).order_by(TaskInstance.finished_at.asc(), TaskInstance.id.asc()).all()]
            for rid in run_ids:
                if len(out["created"]) >= MAX_TICK_BATCH:
                    break
                try:
                    _process_retry_candidate(db, rid, now_utc, out)
                except Exception as e:
                    db.rollback()
                    logger.error(f"处理自动重试候选 {rid} 异常: {e}", exc_info=True)
                    out["failed"].append({"run_id": rid, "message": str(e)})
        finally:
            if own:
                db.close()
    return out

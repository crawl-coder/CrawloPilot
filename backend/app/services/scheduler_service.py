"""
定时任务调度服务（V3 P4：数据库驱动的调度引擎封装）

旧的 APScheduler 内存 job + 主实例选主锁 + ``updated_at`` 增量同步机制已移除：
- 事实来源是数据库 ``schedule.next_fire_at``（UTC naive，见 app/services/schedule_engine.py）；
- 进程角色为 ``scheduler`` / ``all`` 时，app/worker.py 的周期循环每隔 ``SCHEDULER_TICK_INTERVAL_SECONDS``
  秒调用 ``SchedulerService.tick()``（内部调用 engine.tick() 与 engine.retry_tick()）；
- api 进程创建 / 修改调度只写库：``sync_schedule`` 直接计算并回写 ``next_fire_at`` / ``next_run_time``，
  不注册任何内存 job；
- ``run_now``（立即执行）直接创建运行，不经过 ``next_fire_at``。

保留的兼容接口：
- ``compute_next_fire(schedule, after)``：计算下一次触发时刻（UTC naive）；
- ``_build_trigger`` / ``_fire_schedule``：兼容测试与旧调用；引擎本身不再依赖它们的触发语义；
- ``state()`` / ``loop_alive()``：/readyz 与心跳文件使用。
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.database import SessionLocal
from app.core.time_utils import cn_now, cn_to_utc_naive, utc_now, utc_to_cn_naive
from app.models import Schedule, ScheduleType
from app.services import schedule_engine

logger = logging.getLogger(__name__)

DEFAULT_TZ = schedule_engine.DEFAULT_TZ


class SchedulerService:
    """调度引擎薄封装（无内存 job；触发逻辑在 schedule_engine）"""

    def __init__(self):
        self._started = False
        self._created_at = time.time()
        self._last_tick = None

    # ==================== 生命周期 / 状态 ====================

    @property
    def is_leader(self) -> bool:
        # 不再有选主锁：调度进程（all / scheduler）启动后即视为就绪；api 进程未启动调度循环
        return bool(self._started)

    def start(self):
        if self._started:
            return
        self._started = True
        logger.info("调度引擎已启动（DB 驱动，无内存 job）")

    def shutdown(self):
        if self._started:
            self._started = False
            logger.info("调度引擎已停止")

    def tick(self, now: datetime = None) -> dict:
        """周期循环的一轮：触发到期调度 + 自动重试。"""
        if not self._started:
            self.start()
        try:
            fires = schedule_engine.tick(now)
            retries = schedule_engine.retry_tick(now)
            result = dict(fires)
            result["retries"] = retries
            return result
        finally:
            self._last_tick = time.time()

    def retry_tick(self, now: datetime = None) -> dict:
        return schedule_engine.retry_tick(now)

    def state(self) -> dict:
        """供心跳文件与 /readyz 使用的状态快照"""
        return {
            "ts": time.time(),
            "pid": os.getpid(),
            "leader": self.is_leader,
            "last_tick": self._last_tick,
            "jobs": 0,  # 已无内存 job；保留字段兼容旧心跳文件读取方
        }

    def loop_alive(self) -> bool:
        """调度循环是否在正常运转（启动后尚未跑第一轮时给一个周期的宽限）"""
        from app.core.config import settings
        base = max(int(getattr(settings, "SCHEDULER_SYNC_INTERVAL_SECONDS", 15) or 15),
                   int(getattr(settings, "SCHEDULER_TICK_INTERVAL_SECONDS", 5) or 5))
        limit = max(30, 3 * base)
        ref = self._last_tick or self._created_at
        return time.time() - ref <= limit

    # ==================== 调度定义变更 ====================

    def sync_schedule(self, schedule_id: int, recompute: bool = True):
        """创建 / 更新 / 启用后回写 next_fire_at（UTC naive）并同步 next_run_time（兼容列）。

        api 进程与调度进程共用；只写库，不注册内存 job。
        recompute=False 时保留已有的 next_fire_at（仅同步 next_run_time），用于只改描述等非触发字段。
        """
        db = SessionLocal()
        try:
            sched = db.query(Schedule).get(schedule_id)
            if not sched:
                return
            active = bool(sched.enabled) and sched.deleted_at is None
            if not active:
                schedule_engine.sync_next_fields(sched, None)
            else:
                now_utc = utc_now()
                if sched.anchor_at is None and sched.schedule_type == ScheduleType.INTERVAL:
                    sched.anchor_at = (cn_to_utc_naive(sched.created_at)
                                       if sched.created_at is not None else now_utc)
                if recompute or sched.next_fire_at is None:
                    nxt = schedule_engine.compute_next_fire(sched, now_utc)
                    schedule_engine.sync_next_fields(sched, nxt)
                else:
                    sched.next_run_time = (utc_to_cn_naive(sched.next_fire_at)
                                           if sched.next_fire_at is not None else None)
            db.commit()
        finally:
            db.close()

    def remove_schedule(self, schedule_id: int):
        """旧接口：内存 job 已不存在，无需移除；数据库中的 next_fire_at 由调用方（停用 / 删除）清理。"""
        return None

    def compute_next_run_time(self, sched: Schedule):
        """按新引擎计算下一次触发时间（北京时间 naive，兼容旧调用）"""
        nxt = schedule_engine.compute_next_fire(sched, utc_now())
        return utc_to_cn_naive(nxt) if nxt is not None else None

    # ==================== 立即执行 / 兼容 ====================

    def run_now(self, schedule_id: int) -> dict:
        """立即执行一次（不改变周期；忽略 enabled 状态；不占 next_fire 槽位）。"""
        return schedule_engine.run_now(schedule_id)

    def _fire_schedule(self, schedule_id: int, ignore_enabled: bool = False,
                       expected_run_at=None) -> dict:
        """兼容旧内部调用：直接创建一次运行并记录 schedule_fire。"""
        return schedule_engine.fire_direct(schedule_id, expected_run_at,
                                           ignore_enabled=ignore_enabled)

    # ==================== 兼容辅助（不再用于触发） ====================

    def _build_trigger(self, sched: Schedule):
        """旧测试 / 调试用：按调度配置构建 APScheduler 触发器（引擎不依赖它触发）"""
        try:
            tz = ZoneInfo(sched.timezone or DEFAULT_TZ)
        except Exception:
            logger.warning(f"调度 {sched.id} 时区非法: {sched.timezone}，回退到 {DEFAULT_TZ}")
            tz = ZoneInfo(DEFAULT_TZ)
        if sched.schedule_type == ScheduleType.CRON:
            if not sched.cron_expr:
                return None
            try:
                return CronTrigger.from_crontab(sched.cron_expr, timezone=tz)
            except Exception as e:
                logger.warning(f"调度 {sched.id} cron 表达式非法: {sched.cron_expr} ({e})")
                return None
        if sched.schedule_type == ScheduleType.INTERVAL:
            seconds = sched.interval_seconds or 60
            return IntervalTrigger(seconds=seconds, start_date=self._interval_anchor(sched),
                                   timezone=ZoneInfo(DEFAULT_TZ))
        if sched.schedule_type == ScheduleType.ONCE:
            if not sched.run_at:
                return None
            return DateTrigger(run_date=sched.run_at, timezone=tz)
        return None

    @staticmethod
    def _interval_anchor(sched: Schedule) -> datetime:
        """间隔调度的相位锚点（北京时间 aware）：优先 anchor_at（UTC naive 转北京时间）"""
        if getattr(sched, "anchor_at", None) is not None:
            anchor = utc_to_cn_naive(sched.anchor_at)
        else:
            anchor = sched.created_at or sched.last_run_at or cn_now()
        return anchor.replace(tzinfo=ZoneInfo(DEFAULT_TZ)) if anchor.tzinfo is None else anchor


# ==================== 模块级入口 ====================

def compute_next_fire(schedule: Schedule, after: datetime = None) -> datetime:
    """计算下一次触发时刻（UTC naive）"""
    return schedule_engine.compute_next_fire(schedule, after)


def tick(now: datetime = None, db=None) -> dict:
    """调度进程一轮：触发 + 错过补偿 + 自动重试"""
    fires = schedule_engine.tick(now, db=db)
    retries = schedule_engine.retry_tick(now, db=db)
    result = dict(fires)
    result["retries"] = retries
    return result


def retry_tick(now: datetime = None, db=None) -> dict:
    """自动重试一轮"""
    return schedule_engine.retry_tick(now, db=db)


def run_now(schedule_id: int, db=None) -> dict:
    """立即执行一次（不经过 next_fire）"""
    return schedule_engine.run_now(schedule_id, db=db)


_scheduler_service: SchedulerService = None


def get_scheduler_service() -> SchedulerService:
    global _scheduler_service
    if _scheduler_service is None:
        _scheduler_service = SchedulerService()
    return _scheduler_service

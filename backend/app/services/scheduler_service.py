"""
定时任务调度服务（V3 P4：数据库驱动的调度引擎封装）

- 事实来源是数据库 ``schedule.next_fire_at``（UTC naive，触发逻辑见 app/services/schedule_engine.py）；
  没有 APScheduler 内存 job、选主锁与增量同步；
- 进程角色为 ``scheduler`` / ``all`` 时，app/worker.py 的周期循环每隔 ``SCHEDULER_TICK_INTERVAL_SECONDS``
  秒调用 ``SchedulerService.tick()``（engine.tick() 触发 + 补记中断触发，engine.retry_tick() 自动重试）；
- 调度定义变更（api / all 进程）：``sync_schedule`` 计算并回写 ``next_fire_at`` / ``next_run_time``，只写库；
- ``run_now``（立即执行）直接创建运行，不经过 ``next_fire_at``；
- ``state()`` / ``loop_alive()``：心跳文件（compose 健康检查）与 /readyz 使用。
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime

from app.core.database import SessionLocal
from app.core.time_utils import cn_to_utc_naive, utc_now, utc_to_cn_naive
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
    def running(self) -> bool:
        """调度循环是否已启动（all / scheduler 角色启动后为 True；api 进程不启动）"""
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
            "running": self.running,
            # 旧心跳文件 / 就绪检查字段名（已无选主，与 running 同值），保留给外部监控读取
            "leader": self.running,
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

    # ==================== 立即执行 ====================

    def run_now(self, schedule_id: int) -> dict:
        """立即执行一次（不改变周期；忽略 enabled 状态；不占 next_fire 槽位）。"""
        return schedule_engine.run_now(schedule_id)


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

"""
定时任务调度服务（进程内 APScheduler）

- 由运行调度器的进程（PROCESS_ROLE=all / scheduler，见 app/worker.py）启停；多实例时 MySQL 选主锁保证只有
  一个实例真正触发
- 启动时从 DB 加载 enabled 调度注册 job，并做错跑检测（记录 skipped，不追跑）
- V3 P2：调度定义经 DB 传播——调度进程每 SCHEDULER_SYNC_INTERVAL_SECONDS 秒按 ``updated_at`` 增量同步
  （``sync_from_db``），并比对启用中的调度 ID 感知删除 / 停用；api 进程（PROCESS_ROLE=api，或本进程不是
  主实例）的 ``sync_schedule`` 只计算并回写 next_run_time，不注册内存 job
- 触发时：校验 + 并发守卫 + 幂等（唯一索引兜底）+ 经 run_service 创建运行；"立即执行"（run_now）在调用方
  进程直接创建运行，不经调度器
"""
import logging
import os
import time
from datetime import datetime, timedelta
from app.core.time_utils import cn_now
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.database import SessionLocal
from app.models import Schedule, ScheduleType, TaskInstance

logger = logging.getLogger(__name__)

DEFAULT_TZ = "Asia/Shanghai"
# 增量同步的回看窗口：updated_at 在事务提交前就已确定，晚提交的修改可能早于上次水位线
SYNC_OVERLAP_SECONDS = 60


def _schedule_fingerprint(sched: Schedule) -> tuple:
    """决定 job 触发时刻的字段；只有它们变化才重新注册（next_run_time / 运行统计的写入不算）"""
    stype = sched.schedule_type.value if hasattr(sched.schedule_type, "value") else sched.schedule_type
    return (stype, sched.cron_expr, sched.interval_seconds,
            sched.run_at.isoformat() if sched.run_at else None,
            sched.timezone or DEFAULT_TZ,
            sched.created_at.isoformat() if sched.created_at else None)


class SchedulerService:
    """调度器：与数据库 Schedule 记录一一对应，job_id = schedule-{id}"""

    def __init__(self):
        self.scheduler = BackgroundScheduler(timezone=ZoneInfo(DEFAULT_TZ))
        self._started = False
        self._is_leader = False
        self._lock_conn = None
        self._lock_session = None
        # 增量同步状态：已注册 job 的调度 → 指纹；已处理到的 updated_at 水位线
        self._fingerprints: dict = {}
        self._watermark = None
        self._created_at = time.time()
        self._last_tick = None
        self._standby_logged = False

    # ==================== 多实例选主锁 ====================

    def _acquire_leader_lock(self) -> bool:
        """尝试获取调度器主实例锁（MySQL GET_LOCK，连接断开自动释放）。

        多实例部署时只有一个实例能拿到锁并运行调度器，其余实例为备实例，由同步循环定期重试，
        主实例退出后接管，避免同一 cron 被多个进程同时触发。
        """
        from app.core.config import settings
        if settings.DATABASE_TYPE != "mysql":
            return True  # sqlite/单实例：无锁需求
        try:
            from sqlalchemy import text
            db = SessionLocal()
            conn = db.connection()
            result = conn.execute(
                text("SELECT GET_LOCK('crawlopilot_scheduler_leader', 0)")
            ).scalar()
            if result == 1:
                self._lock_conn = conn
                self._lock_session = db
                logger.info("获取调度器主实例锁成功，本实例作为调度主节点")
                self._standby_logged = False
                return True
            if not self._standby_logged:
                logger.info("调度器主实例锁被其他实例持有，本实例为备实例（定期重试）")
                self._standby_logged = True
            db.close()
            return False
        except Exception as e:
            logger.warning(f"获取调度器主实例锁失败（降级为单实例模式）: {e}")
            return True

    def _lock_alive(self) -> bool:
        """主实例的锁连接是否仍然有效（连接断开 = 锁已被 MySQL 释放）"""
        if self._lock_conn is None:
            return True  # sqlite / 降级模式：没有锁连接
        try:
            from sqlalchemy import text
            owner = self._lock_conn.execute(
                text("SELECT IS_USED_LOCK('crawlopilot_scheduler_leader') = CONNECTION_ID()")
            ).scalar()
            return bool(owner)
        except Exception as e:
            logger.warning(f"调度器主实例锁连接失效: {e}")
            return False

    def _release_leader_lock(self):
        """释放调度器主实例锁"""
        if self._lock_conn is not None:
            try:
                from sqlalchemy import text
                self._lock_conn.execute(text("SELECT RELEASE_LOCK('crawlopilot_scheduler_leader')"))
            except Exception as e:
                logger.warning(f"释放调度器主实例锁失败: {e}")
            finally:
                for closer in (self._lock_conn, self._lock_session):
                    try:
                        if closer is not None:
                            closer.close()
                    except Exception:
                        pass
                self._lock_conn = None
                self._lock_session = None

    # ==================== 生命周期 ====================

    @property
    def is_leader(self) -> bool:
        return bool(self._is_leader and self._started)

    def start(self):
        """启动调度器并从 DB 恢复 job（拿不到选主锁时为备实例，由 tick() 定期重试）"""
        if self._started:
            return
        if not self._acquire_leader_lock():
            self._is_leader = False
            return
        self._is_leader = True
        if self.scheduler.state != 0:  # 不是 STATE_STOPPED（防御：重复启动）
            self.scheduler = BackgroundScheduler(timezone=ZoneInfo(DEFAULT_TZ))
        self.scheduler.start()
        self._started = True
        self._fingerprints = {}
        self._watermark = None
        self._recover_from_db()
        logger.info("调度器已启动，已从 DB 恢复定时任务")

    def shutdown(self):
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False
            logger.info("调度器已停止")
        self._is_leader = False
        self._fingerprints = {}
        self._release_leader_lock()

    def tick(self):
        """同步循环的一轮（app/worker.py 每 SCHEDULER_SYNC_INTERVAL_SECONDS 秒调用）：选主 + 增量同步"""
        try:
            if self._started and not self._lock_alive():
                logger.warning("调度器失去主实例锁，停止本地调度并重新竞选")
                self.shutdown()
            if not self._started:
                self.start()
            if self._started:
                self.sync_from_db()
        finally:
            self._last_tick = time.time()

    def state(self) -> dict:
        """供心跳文件与 /readyz 使用的状态快照"""
        return {
            "ts": time.time(),
            "pid": os.getpid(),
            "leader": self.is_leader,
            "last_tick": self._last_tick,
            "jobs": len(self._fingerprints),
        }

    def loop_alive(self) -> bool:
        """同步循环是否在正常运转（启动后尚未跑第一轮时给一个周期的宽限）"""
        from app.core.config import settings
        limit = max(30, 3 * int(settings.SCHEDULER_SYNC_INTERVAL_SECONDS))
        ref = self._last_tick or self._created_at
        return time.time() - ref <= limit

    def _recover_from_db(self):
        """启动恢复：错跑检测 + 注册所有 enabled 调度"""
        db = SessionLocal()
        try:
            now = cn_now()
            window = timedelta(hours=int(os.environ.get("SCHEDULE_COMPENSATION_HOURS", "24")))
            self._advance_watermark(
                db.query(Schedule.updated_at).order_by(Schedule.updated_at.desc()).limit(1).scalar())
            rows = db.query(Schedule).filter(Schedule.enabled == True, Schedule.deleted_at.is_(None)).all()
            for sched in rows:
                # 单调度异常隔离：一条脏数据（如非法 cron）不能中断整体恢复
                try:
                    if sched.schedule_type == ScheduleType.ONCE:
                        if sched.run_at and sched.run_at < now:
                            # 一次性调度已过期：停用并记录 skipped
                            sched.enabled = False
                            sched.next_run_time = None
                            sched.last_run_status = "skipped"
                            db.commit()
                            continue
                    elif sched.next_run_time and sched.next_run_time < now:
                        # 错跑检测：补偿窗口内记录 skipped，超窗只推进不执行
                        if sched.next_run_time >= now - window:
                            sched.last_run_status = "skipped"
                            db.commit()
                    self._register_job(sched)
                    self._sync_next_run_time(db, sched)
                    db.commit()
                except Exception as e:
                    db.rollback()
                    logger.error(f"恢复调度 {sched.id} 失败（已跳过，不影响其他调度）: {e}")
        finally:
            db.close()

    # ==================== DB 增量同步（V3 P2） ====================

    def _advance_watermark(self, value):
        if value is not None and (self._watermark is None or value > self._watermark):
            self._watermark = value

    def sync_from_db(self) -> dict:
        """从 DB 同步调度定义到本进程的 APScheduler（仅主实例调用）。

        1. 增量：``updated_at >= 水位线 - SYNC_OVERLAP_SECONDS`` 的行，启用中的按指纹判断是否需要
           （重新）注册，停用 / 软删除的移除 job；
        2. 兜底：比对启用中的调度 ID 与已注册集合，补注册遗漏的、移除已不存在（硬删除）的。
        返回 {"added": [...], "updated": [...], "removed": [...]}（测试与日志用）。"""
        out = {"added": [], "updated": [], "removed": []}
        if not self._started:
            return out
        db = SessionLocal()
        try:
            q = db.query(Schedule)
            if self._watermark is not None:
                q = q.filter(Schedule.updated_at >= self._watermark - timedelta(seconds=SYNC_OVERLAP_SECONDS))
            changed = q.all()
            seen = set()
            for sched in changed:
                seen.add(sched.id)
                self._advance_watermark(sched.updated_at)
                self._apply_row(db, sched, out)

            active_ids = {sid for (sid,) in db.query(Schedule.id).filter(
                Schedule.enabled == True, Schedule.deleted_at.is_(None))}
            for sid in list(self._fingerprints):
                if sid not in active_ids:
                    self.remove_schedule(sid)
                    out["removed"].append(sid)
            for sid in active_ids - set(self._fingerprints) - seen:
                sched = db.get(Schedule, sid)
                if sched is not None:
                    self._apply_row(db, sched, out)
        finally:
            db.close()
        if any(out.values()):
            logger.info(f"调度定义同步：新增 {out['added']}，修改 {out['updated']}，移除 {out['removed']}")
        return out

    def _apply_row(self, db, sched: Schedule, out: dict):
        sid = sched.id
        try:
            active = bool(sched.enabled) and sched.deleted_at is None
            if not active:
                if sid in self._fingerprints:
                    self.remove_schedule(sid)
                    out["removed"].append(sid)
                return
            fp = _schedule_fingerprint(sched)
            prev = self._fingerprints.get(sid)
            if prev == fp and self.scheduler.get_job(self._job_id(sid)):
                return
            self._register_job(sched)
            if not self.scheduler.get_job(self._job_id(sid)):
                return  # 触发器构建失败（非法 cron 等），已告警
            old_next = sched.next_run_time
            self._sync_next_run_time(db, sched)
            if sched.next_run_time != old_next:
                db.commit()
            out["updated" if prev is not None else "added"].append(sid)
        except Exception as e:
            db.rollback()
            logger.error(f"同步调度 {sid} 失败（已跳过）: {e}")

    # ==================== job 管理 ====================

    def sync_schedule(self, schedule_id: int):
        """创建/更新后回写 next_run_time。

        本进程是调度主实例（PROCESS_ROLE=all 且持有选主锁）时顺带立即注册 job（省去一个同步周期）；
        否则（api 角色 / 备实例）只写库，由调度进程的 ``sync_from_db`` 感知。"""
        db = SessionLocal()
        try:
            sched = db.query(Schedule).get(schedule_id)
            if not sched:
                return
            active = bool(sched.enabled) and sched.deleted_at is None
            if self._started:
                if active:
                    self._register_job(sched)
                    self._sync_next_run_time(db, sched)
                else:
                    self.remove_schedule(schedule_id)
                    sched.next_run_time = None
            else:
                sched.next_run_time = self.compute_next_run_time(sched) if active else None
            db.commit()
        finally:
            db.close()

    def compute_next_run_time(self, sched: Schedule):
        """不依赖运行中的 APScheduler，按触发器计算下一次触发时间（北京时间 naive）"""
        trigger = self._build_trigger(sched)
        if trigger is None:
            return None
        now = datetime.now(ZoneInfo(DEFAULT_TZ))
        nxt = trigger.get_next_fire_time(None, now)
        if nxt is None:
            return None
        return nxt.astimezone(ZoneInfo(DEFAULT_TZ)).replace(tzinfo=None)

    def remove_schedule(self, schedule_id: int):
        """移除本进程的 job（api 角色下没有 job，等同空操作；调度进程靠 sync_from_db 感知）"""
        self._fingerprints.pop(schedule_id, None)
        job_id = self._job_id(schedule_id)
        if self.scheduler.get_job(job_id):
            self.scheduler.remove_job(job_id)

    def run_now(self, schedule_id: int) -> dict:
        """立即执行一次（不改变周期；忽略 enabled 状态；不占幂等槽位）。

        返回 {"ok": bool, "task_id"?, "reason"?}；被并发守卫拦截或创建失败时 ok=False 并给出原因。
        """
        return self._fire_schedule(schedule_id, ignore_enabled=True, expected_run_at=None)

    @staticmethod
    def _job_id(schedule_id: int) -> str:
        return f"schedule-{schedule_id}"

    def _register_job(self, sched: Schedule):
        trigger = self._build_trigger(sched)
        if trigger is None:
            logger.warning(f"调度 {sched.id} 无法构建触发器，跳过注册")
            return
        job_id = self._job_id(sched.id)
        if self.scheduler.get_job(job_id):
            self.scheduler.remove_job(job_id)
        self.scheduler.add_job(
            self._fire_schedule,
            trigger=trigger,
            id=job_id,
            args=[sched.id],
            misfire_grace_time=60,
            coalesce=True,
            max_instances=1,
            replace_existing=True,
        )
        self._fingerprints[sched.id] = _schedule_fingerprint(sched)
        logger.info(f"注册调度 job {job_id}: type={sched.schedule_type.value}, enabled={sched.enabled}")

    def _build_trigger(self, sched: Schedule):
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
            # 锚点：以调度创建时间为相位起点，重启 / 编辑不再重置相位（下一次 = 锚点 + k × 间隔）
            return IntervalTrigger(seconds=seconds, start_date=self._interval_anchor(sched),
                                   timezone=ZoneInfo(DEFAULT_TZ))
        if sched.schedule_type == ScheduleType.ONCE:
            if not sched.run_at:
                return None
            return DateTrigger(run_date=sched.run_at, timezone=tz)
        return None

    @staticmethod
    def _interval_anchor(sched: Schedule) -> datetime:
        """间隔调度的相位锚点（库里的时间统一是北京时间 naive）。

        用 created_at：它不随编辑、重启或任务完成变化。没有时退回上次触发时间，再退回当前时间。
        （不用 last_run_at：它会被任务完成时间覆盖，不是触发时刻。）
        """
        anchor = sched.created_at or sched.last_run_at or cn_now()
        return anchor.replace(tzinfo=ZoneInfo(DEFAULT_TZ)) if anchor.tzinfo is None else anchor

    def _sync_next_run_time(self, db, sched: Schedule):
        job = self.scheduler.get_job(self._job_id(sched.id))
        # 调度器未启动时 job 处于 pending，没有 next_run_time 属性
        if job and getattr(job, "next_run_time", None):
            # 统一存储北京时间（Asia/Shanghai）naive，与数据库其他时间一致
            sched.next_run_time = job.next_run_time.astimezone(
                ZoneInfo(DEFAULT_TZ)
            ).replace(tzinfo=None)
        else:
            sched.next_run_time = None

    # ==================== 触发 ====================

    def _fire_schedule(self, schedule_id: int, ignore_enabled: bool = False, expected_run_at=None) -> dict:
        """触发一次调度，返回 {"ok": bool, "task_id"?, "mode"?, "reason"?}"""
        db = SessionLocal()
        fire_slot = expected_run_at or cn_now()
        try:
            sched = db.query(Schedule).get(schedule_id)
            if not sched:
                return {"ok": False, "reason": "调度不存在"}
            if not ignore_enabled and not sched.enabled:
                return {"ok": False, "reason": "调度已停用"}

            # 周期触发用当前时刻占幂等槽位；run-now 传 None（唯一约束允许多个 NULL，不撞周期触发）
            if expected_run_at is None and not ignore_enabled:
                expected_run_at = cn_now()
            fire_slot = expected_run_at or cn_now()

            # 并发守卫：同调度活跃任务数 >= max_concurrency 则跳过（心跳超期的僵尸不计入）
            from app.services.run_state import counted_active_filter
            running = db.query(TaskInstance).filter(
                TaskInstance.schedule_id == schedule_id,
                counted_active_filter(),
            ).count()
            if running >= (sched.max_concurrency or 1):
                reason = (
                    f"调度并发守卫：该调度运行中 / 排队中的任务 {running} 个，"
                    f"已达上限 {sched.max_concurrency or 1}"
                )
                logger.warning(f"调度 {schedule_id} 触发被拦截: {reason}")
                _record_fire(schedule_id, fire_slot, "skipped_overlap", message=reason)
                return {"ok": False, "reason": reason, "blocked": True}
            from app.services.run_service import create_run
            from app.services.run_params import schedule_effective_params
            # 任务参数（V3 P3）：调度新列优先（spider_args / settings / env），旧 retry_strategy 只读兼容；
            # 都没有时沿用旧 spider.schedule_config
            sched_spider_args, sched_settings, sched_env = schedule_effective_params(sched)
            legacy_cfg = sched.retry_strategy if isinstance(sched.retry_strategy, dict) else {}
            legacy_args = legacy_cfg.get("args")
            if not any((sched_spider_args, sched_settings, sched_env, legacy_args)) and sched.spider:
                spider_cfg = sched.spider.schedule_config or {}
                if isinstance(spider_cfg, dict):
                    sched_spider_args = spider_cfg.get("spider_args") if isinstance(spider_cfg.get("spider_args"), dict) else None
                    sched_settings = spider_cfg.get("settings") if isinstance(spider_cfg.get("settings"), dict) else None
                    sched_env = spider_cfg.get("env") if isinstance(spider_cfg.get("env"), dict) else None
                    legacy_args = spider_cfg.get("args")
            # 本地执行的权限按调度创建人判断（调度器没有登录用户）
            actor = None
            if sched.created_by:
                from app.models import User
                actor = db.query(User).get(sched.created_by)
            # V3 P2：经统一创建服务——有 target 时创建 Agent v1 运行（排队等领取），否则沿用 node_id（旧执行器 / 本地）
            result = create_run(
                db,
                spider_id=sched.spider_id,
                target=sched.target,
                node_id=sched.node_id,
                schedule_id=sched.id,
                scheduled_for=expected_run_at,
                legacy_args=legacy_args,
                env=sched_env if isinstance(sched_env, dict) else None,
                settings=sched_settings if isinstance(sched_settings, dict) else None,
                spider_args=sched_spider_args if isinstance(sched_spider_args, dict) else None,
                # Schedule.timeout_seconds 下发（0 表示不限；为空时按爬虫配置 / 全局默认）
                timeout_seconds=sched.timeout_seconds,
                actor=actor,
                trigger="schedule",
            )

            sched.last_run_at = cn_now()
            sched.last_run_status = "running"
            sched.last_run_task_id = result["task_id"]
            sched.run_count = (sched.run_count or 0) + 1
            if sched.schedule_type == ScheduleType.ONCE:
                # 一次性调度触发后停用
                sched.enabled = False
                sched.next_run_time = None
                self.remove_schedule(sched.id)
            else:
                self._sync_next_run_time(db, sched)
            db.commit()
            logger.info(
                f"调度 {schedule_id} 触发成功: task={result['task_id']}, "
                f"mode={result.get('mode')}"
            )
            _record_fire(schedule_id, fire_slot, "created", run_id=result["task_id"])
            return {"ok": True, "task_id": result["task_id"], "mode": result.get("mode")}
        except Exception as e:
            logger.error(f"调度 {schedule_id} 触发失败: {e}", exc_info=not isinstance(e, ValueError))
            db.rollback()
            sched = db.query(Schedule).get(schedule_id)
            if sched:
                sched.last_run_status = "failed"
                db.commit()
            blocked = "并发守卫" in str(e)
            _record_fire(schedule_id, fire_slot,
                         "skipped_overlap" if blocked else "failed", message=str(e) or e.__class__.__name__)
            return {"ok": False, "reason": str(e) or e.__class__.__name__, "blocked": blocked}
        finally:
            db.close()


def _record_fire(schedule_id: int, scheduled_for, outcome: str, run_id=None, message: str = None):
    """写一条调度触发记录（schedule_fire，计划 4.3）：created / skipped_overlap / failed。失败不影响触发本身。"""
    from app.models import ScheduleFire
    db = SessionLocal()
    try:
        db.add(ScheduleFire(schedule_id=schedule_id, scheduled_for=scheduled_for, outcome=outcome,
                            run_id=run_id, message=(message or None) and message[:2000], created_at=cn_now()))
        db.commit()
    except Exception as e:
        logger.warning(f"写调度触发记录失败 schedule={schedule_id}: {e}")
        db.rollback()
    finally:
        db.close()


_scheduler_service: SchedulerService = None


def get_scheduler_service() -> SchedulerService:
    global _scheduler_service
    if _scheduler_service is None:
        _scheduler_service = SchedulerService()
    return _scheduler_service

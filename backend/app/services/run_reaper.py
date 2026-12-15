"""
运行回收（reaper，V3 计划 5.1，P1）

周期任务（lifespan 后台任务，受 BACKGROUND_TASKS_ENABLED 控制），每 RUN_REAPER_INTERVAL_SECONDS 秒一轮：

| 对象 | 条件 | 结果 |
|---|---|---|
| RUNNING / PAUSED | 最近心跳（last_heartbeat_at，旧数据退回 started_at / claimed_at / created_at）早于 RUN_HEARTBEAT_TIMEOUT_SECONDS | LOST（failure_class=heartbeat_lost） |
| PENDING 且未领取（QUEUED） | queued_at 早于 RUN_QUEUE_TIMEOUT_SECONDS | FAILED（failure_class=no_capacity） |
| PENDING 且已领取（PREPARING） | 最近心跳 / claimed_at 早于 RUN_PREPARE_TIMEOUT_SECONDS | FAILED（failure_class=prepare_timeout） |
| STOPPING | 进入 STOPPING 超过 RUN_STOP_GRACE_SECONDS | 停止请求之后还有心跳 → CANCELLED（执行器活着、已收到指令）；否则 → LOST（failure_class=stop_unconfirmed） |

- 心跳来源：本地 / SSH / Docker 执行器的监控线程（RUN_HEARTBEAT_INTERVAL_SECONDS），Agent 的 /status 轮询与日志上报。
- V3 P2：Agent 协议 v1 的运行（task_instance.server_id 非空）没有单任务心跳，随服务器心跳上报，按服务器判定
  （app/services/agent_v1.reap_servers）：

  | 对象 | 条件 | 结果 |
  |---|---|---|
  | server（agent_state=online） | last_heartbeat_at 早于 AGENT_OFFLINE_AFTER_SECONDS | agent_state=offline，写 event_outbox(server.offline) |
  | 该服务器上的 RUNNING / PAUSED / STOPPING | 服务器不在线且心跳早于 AGENT_LOST_GRACE_SECONDS（默认 30 分钟） | LOST（failure_class=server_lost） |

  上表第 1 行"单任务心跳超期 → LOST"不作用于 v1 运行；STOPPING 宽限期只作用于服务器在线的 v1 运行
  （服务器离线时等失联宽限期）。reaper 只写 agent_state，不写 admin_state。
- 暂停（PAUSED，计划修订：单机 SIGSTOP 保留）：

  | 对象 | 条件 | 结果 |
  |---|---|---|
  | v1 运行（server_id 非空）PAUSED | 暂停时长（paused_at，旧数据退回 desired_state_at / last_heartbeat_at）超过 RUN_PAUSE_MAX_SECONDS（默认 24h，0 = 不限） | STOPPING（desired_state=stop），由心跳响应下发 stop（Agent 先 SIGCONT 再 SIGTERM；分布式为 cluster shutdown）；之后按 STOPPING 宽限期收敛 |

  暂停中的 v1 运行**不**按"无输出 / 无单任务心跳"判失联（v1 本来就按服务器心跳判定）；服务器失联仍按第 0 步判 LOST。
  旧执行面（server_id 为空）的暂停不受该上限约束（3.1 删除）。
- 启动宽限：控制面启动后的前 RUN_HEARTBEAT_TIMEOUT_SECONDS 秒不做心跳类判定（等 Agent 重新连上来上报），
  首轮只处理排队 / 准备超时。原 task_reconciler 的"启动时跑一次"并入这里（首轮）。
- 多实例：MySQL 上每轮先 `GET_LOCK('crawlopilot_run_reaper', 0)`，拿不到就跳过本轮（单活）；
  SQLite 单实例不加锁。所有写入都是条件 UPDATE，即使两个实例同时跑也不会重复转换。
"""
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, func, or_, text

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.time_utils import cn_now
from app.models import TaskInstance, TaskStatus
from app.services import agent_v1, run_state

logger = logging.getLogger(__name__)

S = TaskStatus
REAPER_LOCK = "crawlopilot_run_reaper"
GC_LOCK = "crawlopilot_artifact_gc"


@contextmanager
def single_active(name: str):
    """多实例单活：MySQL 用 GET_LOCK（非阻塞），拿不到 yield False；其他数据库直接 yield True"""
    if settings.DATABASE_TYPE != "mysql":
        yield True
        return
    db = SessionLocal()
    got = False
    try:
        try:
            got = db.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": name}).scalar() == 1
        except Exception as e:
            logger.warning(f"获取后台任务锁 {name} 失败（按单实例继续）: {e}")
            got = True
        yield got
    finally:
        if got:
            try:
                db.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": name})
            except Exception:
                pass
        db.close()


def _last_seen():
    return func.coalesce(TaskInstance.last_heartbeat_at, TaskInstance.started_at,
                         TaskInstance.claimed_at, TaskInstance.created_at)


def reap_once(db=None, now: Optional[datetime] = None, heartbeat_checks: bool = True) -> Dict[str, List[int]]:
    """执行一轮回收，返回各类被处理的运行 ID。heartbeat_checks=False 时跳过心跳类判定（启动宽限期）。"""
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    out: Dict[str, List[int]] = {"lost": [], "queue_timeout": [], "prepare_timeout": [],
                                 "stop_cancelled": [], "stop_lost": [], "server_offline": [], "server_lost": [],
                                 "pause_expired": []}
    try:
        hb_timeout = settings.RUN_HEARTBEAT_TIMEOUT_SECONDS
        last_seen = _last_seen()

        # 0) Agent v1：服务器心跳超时 → offline；失联超过宽限期 → 其上运行 LOST
        if heartbeat_checks:
            out.update(agent_v1.reap_servers(db, now))

        # 1) 心跳超期 → LOST（只针对旧执行面；v1 运行按服务器判定）
        if heartbeat_checks and hb_timeout > 0:
            cutoff = now - timedelta(seconds=hb_timeout)
            stale_cond = and_(last_seen < cutoff, TaskInstance.server_id.is_(None))
            ids = [r for (r,) in db.query(TaskInstance.id)
                   .filter(TaskInstance.status.in_([S.RUNNING, S.PAUSED]), stale_cond).all()]
            for rid in ids:
                if run_state.finish_run(
                    db, rid, {S.RUNNING, S.PAUSED}, S.LOST, where=stale_cond,
                    failure_class="heartbeat_lost",
                    error_message=f"心跳超期（{hb_timeout}s 内没有执行器 / Agent 心跳），判定失联",
                ):
                    out["lost"].append(rid)

        # 2) 排队超时 → FAILED(no_capacity)
        q_timeout = settings.RUN_QUEUE_TIMEOUT_SECONDS
        if q_timeout and q_timeout > 0:
            cond = and_(TaskInstance.claimed_at.is_(None),
                        func.coalesce(TaskInstance.queued_at, TaskInstance.created_at)
                        < now - timedelta(seconds=q_timeout))
            ids = [r for (r,) in db.query(TaskInstance.id).filter(TaskInstance.status == S.PENDING, cond).all()]
            for rid in ids:
                if run_state.finish_run(
                    db, rid, {S.PENDING}, S.FAILED, where=cond, failure_class="no_capacity",
                    error_message=f"排队超时：{q_timeout}s 内没有执行器领取（节点离线或满载）",
                ):
                    out["queue_timeout"].append(rid)

        # 3) 准备超时 → FAILED(prepare_timeout)
        p_timeout = settings.RUN_PREPARE_TIMEOUT_SECONDS
        if p_timeout and p_timeout > 0:
            cond = and_(TaskInstance.claimed_at.isnot(None),
                        func.coalesce(TaskInstance.last_heartbeat_at, TaskInstance.claimed_at)
                        < now - timedelta(seconds=p_timeout))
            ids = [r for (r,) in db.query(TaskInstance.id).filter(TaskInstance.status == S.PENDING, cond).all()]
            for rid in ids:
                if run_state.finish_run(
                    db, rid, {S.PENDING}, S.FAILED, where=cond, failure_class="prepare_timeout",
                    error_message=f"准备阶段超时：{p_timeout}s 内进程未启动（依赖安装 / 上传 / 镜像构建过慢或执行器已退出）",
                ):
                    out["prepare_timeout"].append(rid)

        # 4) STOPPING 宽限期
        grace = settings.RUN_STOP_GRACE_SECONDS
        if heartbeat_checks and grace is not None and grace >= 0:
            since = func.coalesce(TaskInstance.desired_state_at, TaskInstance.created_at)
            # v1 运行：服务器离线时不在这里判，等失联宽限期（第 0 步）
            expired = and_(since < now - timedelta(seconds=grace),
                           or_(TaskInstance.server_id.is_(None),
                               TaskInstance.server_id.in_(agent_v1.online_server_ids())))
            rows = db.query(TaskInstance.id, TaskInstance.last_heartbeat_at, TaskInstance.desired_state_at) \
                .filter(TaskInstance.status == S.STOPPING, expired).all()
            for rid, beat, asked in rows:
                if beat and asked and beat > asked:
                    if run_state.finish_run(db, rid, {S.STOPPING}, S.CANCELLED, where=expired,
                                            finish_reason="stop_grace_expired"):
                        out["stop_cancelled"].append(rid)
                elif run_state.finish_run(
                    db, rid, {S.STOPPING}, S.LOST, where=expired, failure_class="stop_unconfirmed",
                    error_message=f"已请求停止，{grace}s 宽限期内执行器没有确认且没有心跳，判定失联",
                ):
                    out["stop_lost"].append(rid)

        # 5) 暂停超过上限 → STOPPING（只针对 Agent v1 运行；控制面经心跳响应下发 stop）
        pause_max = int(settings.RUN_PAUSE_MAX_SECONDS or 0)
        if pause_max > 0:
            paused_since = func.coalesce(TaskInstance.paused_at, TaskInstance.desired_state_at,
                                         TaskInstance.last_heartbeat_at, TaskInstance.created_at)
            cond = and_(TaskInstance.server_id.isnot(None),
                        paused_since < now - timedelta(seconds=pause_max))
            ids = [r for (r,) in db.query(TaskInstance.id).filter(TaskInstance.status == S.PAUSED, cond).all()]
            for rid in ids:
                if run_state.transition(
                    db, rid, {S.PAUSED}, S.STOPPING, where=cond, desired_state="stop",
                    error_message=f"暂停超过 {pause_max}s（RUN_PAUSE_MAX_SECONDS），平台自动停止",
                    event={"reason": "pause_timeout"},
                ):
                    out["pause_expired"].append(rid)
    finally:
        if own:
            db.close()
    if any(out.values()):
        logger.warning(f"reaper: {({k: v for k, v in out.items() if v})}")
    return out


class RunReaper:
    """lifespan 用：记住进程启动时间，实现启动宽限"""

    def __init__(self):
        self.started_at = cn_now()
        self.rounds = 0

    def tick(self) -> Optional[Dict[str, List[int]]]:
        with single_active(REAPER_LOCK) as active:
            if not active:
                return None
            in_grace = (cn_now() - self.started_at).total_seconds() < settings.RUN_HEARTBEAT_TIMEOUT_SECONDS
            if self.rounds == 0:
                logger.info("reaper 首轮（启动对账）" + ("：启动宽限期内跳过心跳判定" if in_grace else ""))
            self.rounds += 1
            return reap_once(heartbeat_checks=not in_grace)


def gc_tick() -> Optional[Dict[str, int]]:
    """代码包 / 工作目录 / outbox 回收（周期任务）"""
    from app.services.code_revision import gc
    with single_active(GC_LOCK) as active:
        if not active:
            return None
        db = SessionLocal()
        try:
            result = gc(db)
            # V3 P2：终态运行日志压缩（RUN_LOG_GZIP）+ 按月保留清理
            from app.services.log_store import maintain as maintain_logs
            try:
                result.update(maintain_logs(db))
            except Exception as e:  # pragma: no cover
                logger.warning(f"运行日志维护失败: {e}")
        finally:
            db.close()
    if any(result.values()):
        logger.info(f"代码包回收: {result}")
    return result

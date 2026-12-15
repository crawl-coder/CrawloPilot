"""后台作业队列（3.0 前修复：作业不再跑在 API 进程的 daemon 线程里）

适用表：``project_job``（Git 同步 / 构建，services/project_jobs.py）与 ``server_job``（Agent 安装 / 升级 / 诊断，
services/agent_deploy_service.py）。

- 提交：路由只写一行 ``status=pending`` 并提交，立即返回 202 + 作业 ID（响应不变）；
- 领取：条件 UPDATE ``SET status='running', started_at=now WHERE id=? AND status='pending'``，rowcount=1 才执行，
  多进程 / 多线程并发也只会执行一次；
- 执行进程：``scheduler`` / ``all`` 角色。worker.py 的 ``_job_queue_loop`` 每 ``JOB_POLL_INTERVAL_SECONDS`` 秒领取
  pending 作业并在线程中执行（每类最多 ``JOB_MAX_CONCURRENT`` 个）；``all`` 角色提交后还会立即在本进程领取执行
  （开发 / 单机即时生效）。``api`` 角色只排队，不在进程内执行；
- 回收：进程启动时与每轮循环把 running 超过阈值（按 started_at；``JOB_STALE_SECONDS`` / ``JOB_STALE_SECONDS_BY_TYPE``）
  且不是本进程正在执行的作业、以及 pending 超过阈值仍未被领取的作业置为 failed（"执行进程中断"）。
  表里没有心跳列，以 started_at 作为心跳替代（作业执行期间只追加日志，不刷新时间戳）。服务器作业创建前也会先回收
  该服务器的陈旧作业，残留的 running 不会让服务器永久拒绝新作业。
"""
from __future__ import annotations

import logging
import threading
from datetime import timedelta
from typing import Callable, Dict, List, Optional, Set

from sqlalchemy import update

from app.core.config import settings
from app.core.time_utils import cn_now

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = "执行进程中断"


class _Kind:
    def __init__(self, name: str, model_getter: Callable, runner_getter: Callable, scope_field: str):
        self.name = name
        self._model_getter = model_getter
        self._runner_getter = runner_getter
        self.scope_field = scope_field
        self.threads: Dict[int, threading.Thread] = {}
        self.lock = threading.Lock()

    @property
    def model(self):
        return self._model_getter()

    def runner(self, db, job_id: int) -> None:
        return self._runner_getter()(db, job_id)


def _project_model():
    from app.models import ProjectJob
    return ProjectJob


def _server_model():
    from app.models import ServerJob
    return ServerJob


def _project_runner():
    from app.services.project_jobs import execute_claimed
    return execute_claimed


def _server_runner():
    from app.services.agent_deploy_service import execute_claimed
    return execute_claimed


KINDS: Dict[str, _Kind] = {
    "project": _Kind("project", _project_model, _project_runner, "project_id"),
    "server": _Kind("server", _server_model, _server_runner, "server_id"),
}


def _kind(name: str) -> _Kind:
    try:
        return KINDS[name]
    except KeyError:
        raise ValueError(f"未知的作业类别：{name}")


def executes_in_process(role: Optional[str] = None) -> bool:
    """本进程是否执行后台作业：scheduler / all 角色执行；api 角色只排队。"""
    from app.worker import process_role
    role = role or process_role()
    return role in ("all", "scheduler")


def running_ids(kind: str) -> Set[int]:
    k = _kind(kind)
    with k.lock:
        return {jid for jid, t in k.threads.items() if t.is_alive()}


# ==================== 领取与执行 ====================

def claim(db, kind: str, job_id: int) -> bool:
    """条件 UPDATE 领取：pending → running。返回是否领取成功（调用方负责之后执行）。"""
    model = _kind(kind).model
    res = db.execute(
        update(model)
        .where(model.id == job_id, model.status == "pending")
        .values(status="running", started_at=cn_now())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return bool(res.rowcount)


def _run_claimed(kind: str, job_id: int) -> None:
    from app.core.database import SessionLocal
    k = _kind(kind)
    db = SessionLocal()
    try:
        k.runner(db, job_id)
    except Exception as e:  # pragma: no cover  执行函数自己兜底，这里只防线程静默崩溃
        logger.exception(f"{kind} 作业 #{job_id} 异常: {e}")
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()
        with k.lock:
            k.threads.pop(job_id, None)


def _start_thread(kind: str, job_id: int) -> threading.Thread:
    k = _kind(kind)
    t = threading.Thread(target=_run_claimed, args=(kind, job_id), daemon=True, name=f"{kind}-job-{job_id}")
    with k.lock:
        k.threads[job_id] = t
    t.start()
    return t


def claim_and_start(kind: str, job_id: int) -> bool:
    """领取指定作业并在本进程线程中执行；已被其他进程领取 / 不再 pending 时返回 False。"""
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        ok = claim(db, kind, job_id)
    finally:
        db.close()
    if ok:
        _start_thread(kind, job_id)
    return ok


def submit(kind: str, job_id: int) -> None:
    """路由提交作业行之后调用：api 角色只排队（由 scheduler 进程领取）；all / scheduler 角色立即在本进程领取执行。"""
    if not executes_in_process():
        logger.info(f"{kind} 作业 #{job_id} 已排队（PROCESS_ROLE=api，由 scheduler 进程执行）")
        return
    try:
        claim_and_start(kind, job_id)
    except Exception as e:  # 领取失败不影响提交：作业仍是 pending，作业循环会再领取
        logger.warning(f"{kind} 作业 #{job_id} 立即领取失败（留待作业循环）: {e}")


def wait(kind: str, job_id: int, timeout: float = 30) -> bool:
    """等待本进程正在执行的作业结束（测试 / 调试用）。不在本进程执行时直接返回 True。"""
    k = _kind(kind)
    with k.lock:
        t = k.threads.get(job_id)
    if t is None:
        return True
    t.join(timeout)
    return not t.is_alive()


# ==================== 陈旧作业回收 ====================

def recover_stale(db, kind: str, *, scope_id: Optional[int] = None, now=None) -> List[int]:
    """把陈旧作业置为 failed：running 超过阈值（started_at）且不在本进程执行中；pending 超过阈值仍未被领取。

    scope_id：只处理某个项目 / 服务器的作业（服务器作业创建前调用）。返回被回收的作业 ID。"""
    k = _kind(kind)
    model = k.model
    now = now or cn_now()
    mine = running_ids(kind)
    q = db.query(model).filter(model.status.in_(("pending", "running")))
    if scope_id is not None:
        q = q.filter(getattr(model, k.scope_field) == scope_id)
    recovered: List[int] = []
    for job in q.order_by(model.id).limit(500).all():
        if job.id in mine:
            continue
        limit = settings.job_stale_seconds(job.type)
        cutoff = now - timedelta(seconds=limit)
        if job.status == "running":
            ref = job.started_at or job.created_at
            if ref is None or ref >= cutoff:
                continue
            reason = f"{INTERRUPTED_MESSAGE}（running 超过 {limit} 秒未结束，可能是进程重启 / 崩溃），已标记失败"
        else:
            ref = job.created_at
            if ref is None or ref >= cutoff:
                continue
            reason = f"{INTERRUPTED_MESSAGE}：排队超过 {limit} 秒未被领取（scheduler 进程未运行？），已标记失败"
        res = db.execute(
            update(model)
            .where(model.id == job.id, model.status == job.status)
            .values(status="failed", message=reason[:500], finished_at=now,
                    log=(job.log or "") + f"[{now.strftime('%H:%M:%S')}] {reason}\n")
            .execution_options(synchronize_session=False)
        )
        if res.rowcount:
            recovered.append(job.id)
            logger.warning(f"{kind} 作业 #{job.id}（{job.type}）{reason}")
    db.commit()
    return recovered


# ==================== 作业循环（worker.py 调用） ====================

def tick(now=None) -> Dict[str, Dict[str, list]]:
    """一轮：每类作业先回收陈旧作业，再按空闲名额领取 pending 作业并在线程中执行。"""
    from app.core.database import SessionLocal
    out: Dict[str, Dict[str, list]] = {}
    max_concurrent = max(1, int(settings.JOB_MAX_CONCURRENT or 1))
    for name, k in KINDS.items():
        stats = {"recovered": [], "started": []}
        out[name] = stats
        db = SessionLocal()
        try:
            try:
                stats["recovered"] = recover_stale(db, name, now=now)
            except Exception as e:
                db.rollback()
                logger.warning(f"{name} 作业回收失败: {e}")
            free = max_concurrent - len(running_ids(name))
            if free <= 0:
                continue
            model = k.model
            ids = [jid for (jid,) in db.query(model.id).filter(model.status == "pending")
                   .order_by(model.id).limit(free).all()]
            db.commit()
            for jid in ids:
                if claim(db, name, jid):
                    _start_thread(name, jid)
                    stats["started"].append(jid)
        except Exception as e:
            db.rollback()
            logger.warning(f"{name} 作业领取失败: {e}")
        finally:
            db.close()
    return out

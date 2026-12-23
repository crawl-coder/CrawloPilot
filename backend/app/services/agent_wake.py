"""
唤醒挂起中的 runs/claim 长轮询（3.0.x：停止等指令随 claim 响应下发，协议文档 6.4）

- 长轮询协程按服务器登记一个 asyncio.Event（``register`` / ``unregister``）；
- 运行的 desired_state 变化（停止 / 暂停 / 恢复）时，调用方在**提交前**用 ``mark_run(db, run_id)``
  记下要唤醒的服务器；会话提交成功后（after_commit）才真正唤醒——被唤醒的长轮询重新查库，必须能看到新状态；
  回滚则丢弃；
- 只唤醒本进程内的长轮询。多 API 副本时，挂在其他副本上的长轮询靠数据库轮询兜底
  （AGENT_CLAIM_POLL_INTERVAL_SECONDS，默认 2 秒），指令下发时延上限即该间隔。

唤醒是"尽力而为"：任何异常只记日志，不影响业务事务。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Dict, Iterable, Optional, Set, Tuple

from sqlalchemy import event
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
# server_id -> {(loop, event)}
_WAITERS: Dict[int, Set[Tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}
_INFO_KEY = "agent_wake_servers"


def register(server_id: int) -> Tuple[asyncio.AbstractEventLoop, asyncio.Event]:
    """长轮询开始时登记（须在事件循环线程里调用）"""
    item = (asyncio.get_running_loop(), asyncio.Event())
    with _LOCK:
        _WAITERS.setdefault(int(server_id), set()).add(item)
    return item


def unregister(server_id: int, item) -> None:
    with _LOCK:
        waiters = _WAITERS.get(int(server_id))
        if waiters is not None:
            waiters.discard(item)
            if not waiters:
                _WAITERS.pop(int(server_id), None)


def waiting_count(server_id: Optional[int] = None) -> int:
    with _LOCK:
        if server_id is None:
            return sum(len(v) for v in _WAITERS.values())
        return len(_WAITERS.get(int(server_id), ()))


def notify(server_ids: Iterable[int]) -> int:
    """唤醒这些服务器挂起中的长轮询（线程安全）。返回唤醒的个数。"""
    targets = []
    with _LOCK:
        for sid in {int(s) for s in server_ids if s is not None}:
            targets.extend(_WAITERS.get(sid, ()))
    n = 0
    for loop, ev in targets:
        try:
            loop.call_soon_threadsafe(ev.set)
            n += 1
        except RuntimeError:  # 事件循环已关闭
            continue
    return n


def servers_for_run(db, run_id: int) -> Set[int]:
    """持有该运行的服务器：单机为 run.server_id；分布式为各 run_worker.server_id"""
    from app.models import RunWorker, TaskInstance
    out: Set[int] = set()
    row = db.query(TaskInstance.server_id).filter(TaskInstance.id == int(run_id)).first()
    if row is not None and row[0] is not None:
        out.add(int(row[0]))
    for (sid,) in db.query(RunWorker.server_id).filter(RunWorker.run_id == int(run_id),
                                                       RunWorker.server_id.isnot(None)).all():
        out.add(int(sid))
    return out


def mark_run(db, run_id: int) -> None:
    """记下"该运行的指令有变化"：会话提交后唤醒持有它的服务器的长轮询。查询失败只记日志。"""
    try:
        sids = servers_for_run(db, run_id)
    except Exception as e:  # pragma: no cover - 防御：唤醒失败不影响业务
        logger.debug(f"[run {run_id}] 查询持有服务器失败，跳过唤醒: {e}")
        return
    if sids:
        db.info.setdefault(_INFO_KEY, set()).update(sids)


@event.listens_for(Session, "after_commit")
def _after_commit(session) -> None:
    sids = session.info.pop(_INFO_KEY, None)
    if sids:
        try:
            notify(sids)
        except Exception as e:  # pragma: no cover
            logger.debug(f"唤醒长轮询失败: {e}")


@event.listens_for(Session, "after_rollback")
def _after_rollback(session) -> None:
    session.info.pop(_INFO_KEY, None)

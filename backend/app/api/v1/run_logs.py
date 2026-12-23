"""
运行的日志接口与实时事件流（V3 计划 5.6 / 6.3）

- ``GET /runs/{id}/logs``：服务端流式扫描 LogStore，返回一页行与游标（向前翻页 / 从尾部读 / 合并视图）；
- ``GET /runs/{id}/logs/download``：流式 gzip 下载（合并视图按行首时间戳归并并加 ``[worker] `` 标签）；
- ``GET /runs/{id}/events``：SSE（``text/event-stream``）。鉴权走普通的 ``Authorization`` 头
  （EventSource 不能带请求头，前端用 fetch + ReadableStream 实现 SSE 客户端，见 frontend/src/utils/sse.js）。
  事件：``status``（运行状态快照）、``log``（日志增量，从 LogStore 按字节 offset 跟读，与执行方式和实例数无关）、
  ``stats``（统计快照）、``end``（运行终态且日志已读尽，之后关闭连接）。心跳为注释行 ``: ping``；
  客户端断开即停止（每轮检查 ``request.is_disconnected()``）。
- ``POST /runs/{id}/stream-ticket``：不提供一次性票据（选了 Authorization 头方案；见报告）。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.access import get_task_for_user
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.dependencies import get_current_user
from app.core.permissions import Perm, requires
from app.models import RunWorker, TaskInstance, TaskStatus
from app.services.log_query import WorkerReader, download_stream, encode_cursor, query_logs
from app.services.log_store import get_log_store, valid_worker
from app.services.run_params import mask_text, secret_values_for_run

router = APIRouter(prefix="/runs", tags=["运行"])
spider_router = APIRouter(prefix="/spiders", tags=["运行"])


@spider_router.get("/{spider_id}/runs/trend")
@requires(Perm.SPIDER_READ)
def spider_runs_trend(
    spider_id: int,
    limit: int = 30,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """爬虫最近 N 次运行（旧 → 新）的条目数与时长序列（计划 6.3）"""
    from app.core.access import get_spider_for_user
    from app.services.run_metrics import spider_trend
    spider = get_spider_for_user(db, current_user, spider_id, Perm.SPIDER_READ)
    return {"spider_id": spider.id, "items": spider_trend(db, spider.id, limit)}

TERMINAL = (TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.CANCELLED, TaskStatus.LOST)


def _val(v):
    return v.value if hasattr(v, "value") else v


def _iso(dt):
    return dt.isoformat() if dt else None


@router.get("/{run_id}/logs")
@requires(Perm.TASK_READ)
async def get_run_logs(
    run_id: int,
    worker: Optional[str] = Query(None, description="worker 名，或 all = 合并视图；不传 = 唯一 worker 或合并视图"),
    offset: Optional[str] = Query(None, description="不透明游标（单 worker 为整数，合并视图为 w0:123,w1:456）；不传 = 从尾部读"),
    direction: Optional[str] = Query(None, description="forward / backward；不传且无 offset = 从尾部读"),
    limit: int = 200,
    q: Optional[str] = Query(None, description="关键词（不区分大小写）"),
    level: Optional[str] = Query(None, description="最低级别 DEBUG/INFO/WARNING/ERROR/CRITICAL"),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """日志分页。过滤（级别 + 关键词）先于截取；返回 start_offset（往前翻页）与 next_offset（往后继续读）。"""
    run = get_task_for_user(db, current_user, run_id)
    store = get_log_store()
    final = _val(run.status) in {_val(s) for s in TERMINAL}
    # V3 P3：按运行 env 中引用的密钥值做读取时掩码（不改写日志文件、不影响 offset）
    mask_values = secret_values_for_run(db, run)
    try:
        return await asyncio.to_thread(
            query_logs, store, run.id, created_at=run.created_at, worker=worker, offset=offset,
            direction=direction, limit=limit, level=level, q=q, final=final, mask_values=mask_values,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/{run_id}/logs/download")
@requires(Perm.TASK_READ)
def download_run_logs(
    run_id: int,
    worker: Optional[str] = Query(None, description="worker 名；不传 / all = 全部合并"),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """流式 gzip 下载（合并视图每行前加 ``[worker] `` 标签，按行首时间戳归并）"""
    run = get_task_for_user(db, current_user, run_id)
    store = get_log_store()
    mask_values = secret_values_for_run(db, run)
    try:
        stream, filename = download_stream(store, run.id, worker, created_at=run.created_at,
                                           mask_values=mask_values)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Content-Encoding": "identity",
        "Cache-Control": "no-store",
    }
    return StreamingResponse(stream, media_type="application/gzip", headers=headers)


# ==================== SSE ====================

def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


def _run_snapshot(db: Session, run_id: int) -> Optional[dict]:
    run = db.get(TaskInstance, run_id)
    if run is None:
        return None
    return {
        "id": run.id,
        "status": _val(run.status),
        "desired_state": run.desired_state,
        "finish_reason": run.finish_reason,
        "failure_class": run.failure_class,
        "exit_code": run.exit_code,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "duration": float(run.duration) if run.duration is not None else None,
        "attempt": run.attempt or 1,
    }


def _stats_snapshot(db: Session, run_id: int) -> dict:
    run = db.get(TaskInstance, run_id)
    if run is None:
        return {}
    return {
        "items": run.items if run.items is not None else (run.items_scraped or 0),
        "requests": run.requests or 0,
        "responses": run.responses or 0,
        "errors": run.errors if run.errors is not None else (run.errors_count or 0),
        "bytes": run.bytes or 0,
        "status": _val(run.status),
    }


def _parse_positions(store, run_id, created_at, worker, offset) -> Dict[str, int]:
    workers = store.workers(run_id, created_at=created_at) or ["w0"]
    if worker not in (None, "", "all", "*"):
        workers = [valid_worker(worker)]
    pos: Dict[str, int] = {}
    if offset not in (None, ""):
        for part in str(offset).split(","):
            if ":" in part:
                w, o = part.rsplit(":", 1)
                pos[valid_worker(w)] = max(0, int(o))
            else:
                # 单 worker 整数游标：用于不传 worker 或唯一 worker 的情况
                for w in workers:
                    pos[w] = max(0, int(part))
    for w in workers:
        if w not in pos:
            pos[w] = store.size(run_id, w, created_at=created_at)
    return pos


async def _event_stream(request: Request, run_id: int, worker: Optional[str], offset: Optional[str]):
    store = get_log_store()
    poll = max(0.01, float(settings.RUN_EVENTS_POLL_SECONDS))
    heartbeat = max(0.05, float(settings.RUN_EVENTS_HEARTBEAT_SECONDS))
    started = time.monotonic()
    deadline = started + max(1, int(settings.RUN_EVENTS_MAX_SECONDS))

    # 数据库 / 磁盘读取都放进线程池（asyncio.to_thread），每轮轮询不阻塞事件循环
    def initial():
        db = SessionLocal()
        try:
            run = db.get(TaskInstance, run_id)
            created = run.created_at
            values = secret_values_for_run(db, run) if run is not None else []
            snap = (created, _run_snapshot(db, run_id), _stats_snapshot(db, run_id), values or [])
        finally:
            db.close()
        return snap + (_parse_positions(store, run_id, created, worker, offset),)

    def poll_once():
        db = SessionLocal()
        try:
            if db.get(TaskInstance, run_id) is None:
                return None
            rows = db.query(RunWorker.worker_id).filter(RunWorker.run_id == run_id).all()
            return _run_snapshot(db, run_id), _stats_snapshot(db, run_id), rows
        finally:
            db.close()

    created_at, status, stats, mask_values, positions = await asyncio.to_thread(initial)
    last_status = status
    last_stats = stats
    last_send = time.monotonic()
    yield _sse("status", status)
    yield _sse("stats", stats)
    yield ": connected\n\n"

    while True:
        if await request.is_disconnected():
            return
        if time.monotonic() >= deadline:
            return
        snap = await asyncio.to_thread(poll_once)
        if snap is None:
            yield _sse("end", {"status": None, "reason": "not_found"})
            return
        cur_status, cur_stats, worker_rows = snap
        final = cur_status["status"] in {_val(s) for s in TERMINAL}

        # 新出现的 worker 从 0 开始读（保留其全部日志）
        for (wid,) in worker_rows:
            if wid and wid not in positions:
                positions[wid] = 0

        # 日志增量
        for wid in list(positions):
            reader = WorkerReader(store, run_id, wid, created_at)
            if reader.size <= positions[wid]:
                continue
            page = await asyncio.to_thread(reader.forward, positions[wid], 1000, None, final)
            if page.next != positions[wid]:
                positions[wid] = page.next
            if page.lines:
                for ln in page.lines:
                    ln.text = mask_text(ln.text, mask_values)
                yield _sse("log", {
                    "worker": wid,
                    "lines": [ln.as_dict() for ln in page.lines],
                    "next_offset": page.next,
                    "cursor": encode_cursor(positions),   # 断线重连带上的合并游标（/logs 的 next_offset 同格式）
                    "size": reader.size,
                })
            last_send = time.monotonic()

        if cur_status != last_status:
            last_status = cur_status
            yield _sse("status", cur_status)
            last_send = time.monotonic()
        if cur_stats != last_stats:
            last_stats = cur_stats
            yield _sse("stats", cur_stats)
            last_send = time.monotonic()
        if final:
            # 终态：把剩余日志读尽后发 end 并关闭
            drained = True
            for wid in list(positions):
                reader = WorkerReader(store, run_id, wid, created_at)
                if reader.size > positions[wid]:
                    drained = False
                    page = await asyncio.to_thread(reader.forward, positions[wid], 1000, None, True)
                    positions[wid] = page.next
                    if page.lines:
                        for ln in page.lines:
                            ln.text = mask_text(ln.text, mask_values)
                        yield _sse("log", {"worker": wid, "lines": [ln.as_dict() for ln in page.lines],
                                           "next_offset": page.next, "cursor": encode_cursor(positions),
                                           "size": reader.size})
            if drained:
                yield _sse("end", {"status": cur_status["status"]})
                return
        if time.monotonic() - last_send >= heartbeat:
            yield ": ping\n\n"
            last_send = time.monotonic()
        await asyncio.sleep(poll)


@router.get("/{run_id}/events")
@requires(Perm.TASK_READ)
def run_events(
    run_id: int,
    request: Request,
    worker: Optional[str] = Query(None, description="只看某个 worker；不传 = 全部 worker"),
    offset: Optional[str] = Query(None, description="日志游标（同 /logs 的 next_offset / start_offset）"),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """SSE 实时推送：status、log、stats、end 事件；注释行心跳。鉴权：Authorization 头。"""
    get_task_for_user(db, current_user, run_id)
    if offset:
        try:
            _parse_positions(get_log_store(), run_id, None, worker, offset)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=f"offset 游标格式错误：{e}")
    headers = {
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return StreamingResponse(_event_stream(request, run_id, worker, offset),
                             media_type="text/event-stream", headers=headers)

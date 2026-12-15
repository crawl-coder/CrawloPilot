"""运行计数聚合（替代 spider / schedule 上的累加计数列）

spider.run_count / success_count / error_count 与 schedule.run_count / success_count / fail_count 原来在创建运行、
运行终态时各自 ``+1``：读-改-写，多实例 / 重复终态回调下会计错。3.0 起停止写入，接口返回的同名字段改为按运行表
（task_instance）实时聚合；列本身保留到 3.1 删除。

- run_count：该爬虫 / 调度的全部运行数；
- success_count：SUCCESS；
- error_count（爬虫）/ fail_count（调度）：FAILED / TIMEOUT / LOST（与原终态计数口径一致）。

注意：运行记录按 TASK_RETENTION_DAYS 清理后，计数随之减少（口径 = 当前保留的运行）。

批量读取：``spider_counts(db, ids)`` / ``schedule_counts(db, ids)`` 一次 GROUP BY。单个对象序列化（如
``SpiderOut.from_spider``）用 ``counts_for_object``：会话里已加载的同类对象一起统计并缓存在 ``session.info``
（flush / 提交 / 回滚后失效），列表接口逐个序列化也只查一次，不产生 N+1。
"""
from __future__ import annotations

from typing import Dict, Iterable

from sqlalchemy import case, event, func
from sqlalchemy.orm import Session, object_session

from app.models import Schedule, Spider, TaskInstance, TaskStatus

FAILURE_STATUSES = (TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.LOST)
_CACHE_KEY = "run_counts_cache"


def _aggregate(db, column, ids: Iterable[int], fail_key: str) -> Dict[int, Dict[str, int]]:
    ids = sorted({int(i) for i in ids if i is not None})
    out: Dict[int, Dict[str, int]] = {i: {"run_count": 0, "success_count": 0, fail_key: 0} for i in ids}
    if not ids:
        return out
    success = func.sum(case((TaskInstance.status == TaskStatus.SUCCESS, 1), else_=0))
    failed = func.sum(case((TaskInstance.status.in_(FAILURE_STATUSES), 1), else_=0))
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows = (db.query(column, func.count(TaskInstance.id), success, failed)
                .filter(column.in_(chunk))
                .group_by(column).all())
        for key, total, ok, bad in rows:
            out[int(key)] = {"run_count": int(total or 0), "success_count": int(ok or 0), fail_key: int(bad or 0)}
    return out


def spider_counts(db, spider_ids: Iterable[int]) -> Dict[int, Dict[str, int]]:
    """{spider_id: {"run_count", "success_count", "error_count"}}"""
    return _aggregate(db, TaskInstance.spider_id, spider_ids, "error_count")


def schedule_counts(db, schedule_ids: Iterable[int]) -> Dict[int, Dict[str, int]]:
    """{schedule_id: {"run_count", "success_count", "fail_count"}}"""
    return _aggregate(db, TaskInstance.schedule_id, schedule_ids, "fail_count")


_KINDS = {
    Spider: ("spider", spider_counts, "error_count"),
    Schedule: ("schedule", schedule_counts, "fail_count"),
}


def counts_for_object(obj) -> Dict[str, int]:
    """单个 Spider / Schedule 的计数；同一会话里已加载的同类对象一并聚合并缓存（避免列表序列化 N+1）。"""
    cls = type(obj)
    kind, fn, fail_key = next((v for k, v in _KINDS.items() if isinstance(obj, k)), (None, None, None))
    empty = {"run_count": 0, "success_count": 0, fail_key or "error_count": 0}
    if kind is None or getattr(obj, "id", None) is None:
        return empty
    db = object_session(obj)
    if db is None:
        return empty
    cache = db.info.setdefault(_CACHE_KEY, {}).setdefault(kind, {})
    oid = int(obj.id)
    if oid not in cache:
        ids = {oid}
        # 用 identity key 取 ID，不触发已过期对象的刷新查询
        for key in list(db.identity_map.keys()):
            key_cls, ident = key[0], key[1]
            if issubclass(key_cls, cls) and ident and ident[0] is not None and int(ident[0]) not in cache:
                ids.add(int(ident[0]))
        cache.update(fn(db, ids))
    return cache.get(oid, empty)


@event.listens_for(Session, "after_flush")
@event.listens_for(Session, "after_commit")
@event.listens_for(Session, "after_rollback")
def _invalidate(session, *args):
    session.info.pop(_CACHE_KEY, None)

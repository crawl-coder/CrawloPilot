"""死信管理（V3 P4，计划 6.3）：直接读写 Crawlo 1.8 的 Redis Stream 死信流。

键名与 Crawlo ``crawlo/utils/redis/keys.py`` 的 ``ClusterKeys`` 一致：
    crawlo:{project}[:{spider}]:stream:failed   死信流
    crawlo:{project}[:{spider}]:stream:tasks    主任务流
    crawlo:{project}[:{spider}]:group:workers   消费者组

重投语义与 ``crawlo dead-letter retry``（crawlo/commands/dead_letter.py）保持一致：
逐条把死信字段去掉 retry_count / dead_at / dead_reason / original_message_id、
写入 retry_count=0，XADD 回主任务流（maxlen=100000, approximate=True），再 XDEL 死信；
某条失败不会回滚已搬移的其他消息（与原命令一致）。

连接地址由调用方从 cluster_connection 解密后传入，本模块不落日志、不回显密码。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

KEY_PREFIX = "crawlo"
DEAD_FIELDS = ("retry_count", "dead_at", "dead_reason", "original_message_id")
RETRY_MAXLEN = 100000
DEFAULT_RETRY_LIMIT = 100
MAX_LIMIT = 1000

_PROJECT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SPIDER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class DeadLetterError(ValueError):
    """参数 / 连接错误（路由层转换 HTTP 状态码）"""


def validate_scope(project: Any, spider: Any, *, require_spider: bool = False) -> Tuple[str, Optional[str]]:
    p = str(project or "").strip()
    if not p:
        raise DeadLetterError("必须提供项目名（project）")
    if not _PROJECT_RE.match(p):
        raise DeadLetterError("项目名只能包含字母、数字、下划线、连字符（1-64）")
    s = str(spider or "").strip() or None
    if require_spider and not s:
        raise DeadLetterError("必须提供爬虫名（spider）")
    if s is not None and not _SPIDER_RE.match(s):
        raise DeadLetterError("爬虫名不合法（字母、数字、. _ -，1-128）")
    return p, s


def keys_for(project: str, spider: Optional[str] = None) -> Dict[str, str]:
    namespace = f"{project}:{spider}" if spider else project
    base = f"{KEY_PREFIX}:{namespace}"
    return {
        "namespace": namespace,
        "dead": f"{base}:stream:failed",
        "tasks": f"{base}:stream:tasks",
        "high": f"{base}:stream:tasks:high",
        "group": f"{base}:group:workers",
        "control": f"{base}:control:state",
        "registry_workers": f"{base}:registry:workers",
        "registry_heartbeats": f"{base}:registry:heartbeats",
    }


def make_redis_client(url: str, *, timeout: float = 5.0):
    import redis

    return redis.Redis.from_url(url, socket_connect_timeout=timeout, socket_timeout=timeout,
                                decode_responses=False)


def _s(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def _b(value: Any) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return str(value).encode("utf-8")


def decode_fields(fields: Any) -> Dict[str, str]:
    if not isinstance(fields, dict):
        try:
            fields = dict(fields)
        except Exception:
            return {}
    return {_s(k): _s(v) for k, v in fields.items()}


def _msg_id(value: Any) -> str:
    return _s(value)


def _extract_url(fields: Dict[str, str]) -> Optional[str]:
    direct = fields.get("url") or fields.get("request_url")
    if direct:
        return direct
    raw = fields.get("data")
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return None
    # 广度优先找第一个字符串 url 字段（Crawlo 序列化请求的常见结构）
    queue: List[Any] = [obj]
    seen = 0
    while queue and seen < 1000:
        cur = queue.pop(0)
        seen += 1
        if isinstance(cur, dict):
            for key in ("url", "request_url"):
                val = cur.get(key)
                if isinstance(val, str) and val:
                    return val
            for key in ("request", "meta", "data"):
                if isinstance(cur.get(key), dict):
                    queue.append(cur[key])
            queue.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            queue.extend(cur)
    return None


def _time_text(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    try:
        ts = float(raw)
    except (TypeError, ValueError):
        return raw
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return raw


def serialize_message(msg_id: Any, fields: Any) -> dict:
    f = decode_fields(fields)
    retry_count = 0
    try:
        retry_count = int(f.get("retry_count") or 0)
    except (TypeError, ValueError):
        retry_count = 0
    dead_at = f.get("dead_at")
    return {
        "id": _msg_id(msg_id),
        "url": _extract_url(f),
        "retry_count": retry_count,
        "error": f.get("dead_reason"),
        "dead_at": dead_at,
        "time": _time_text(dead_at),
        "original_message_id": f.get("original_message_id"),
    }


def _xpending_count(client, stream_key: str, group: str) -> int:
    try:
        pending = client.xpending(stream_key, group)
    except Exception:
        return 0
    if isinstance(pending, dict):
        try:
            return int(pending.get("pending") or 0)
        except (TypeError, ValueError):
            return 0
    if isinstance(pending, (tuple, list)) and pending:
        try:
            return int(pending[0] or 0)
        except (TypeError, ValueError):
            return 0
    try:
        return int(pending or 0)
    except (TypeError, ValueError):
        return 0


def _xlen(client, key: str) -> int:
    try:
        return int(client.xlen(key) or 0)
    except Exception:
        return 0


def _scan_keys(client, pattern: str) -> List[str]:
    out: List[str] = []
    if hasattr(client, "scan_iter"):
        for k in client.scan_iter(match=pattern, count=200):
            out.append(_s(k))
    elif hasattr(client, "scan"):
        cursor = 0
        while True:
            cursor, batch = client.scan(cursor=cursor, match=pattern, count=200)
            out.extend(_s(k) for k in batch)
            if str(cursor) in ("0", "b'0'"):
                break
    elif hasattr(client, "keys"):
        out.extend(_s(k) for k in client.keys(pattern))
    return out


def _parse_stream_key(key: str) -> Optional[Tuple[str, Optional[str]]]:
    if not key.startswith(f"{KEY_PREFIX}:"):
        return None
    rest = key[len(KEY_PREFIX) + 1:]
    for suffix in (":stream:failed", ":stream:tasks"):
        if rest.endswith(suffix):
            ns = rest[:-len(suffix)]
            if not ns:
                return None
            if ":" in ns:
                project, spider = ns.split(":", 1)
                if not project:
                    return None
                return project, spider or None
            return ns, None
    return None


def stream_stats(client, project: str, spider: Optional[str] = None) -> dict:
    keys = keys_for(project, spider)
    return {
        "project": project,
        "spider": spider,
        "namespace": keys["namespace"],
        "dead_key": keys["dead"],
        "tasks_key": keys["tasks"],
        "dead_count": _xlen(client, keys["dead"]),
        "task_count": _xlen(client, keys["tasks"]),
        "pending": _xpending_count(client, keys["tasks"], keys["group"]),
    }


def list_streams(client, project: Optional[str] = None, spider: Optional[str] = None) -> dict:
    """列出可查询的 (project, spider) 群组与统计。可按 project / spider 过滤。"""
    if project:
        project, spider = validate_scope(project, spider)
    elif spider:
        raise DeadLetterError("指定 spider 时必须同时提供 project")
    seen: List[Tuple[str, Optional[str]]] = []
    patterns = [f"{KEY_PREFIX}:*:stream:failed", f"{KEY_PREFIX}:*:stream:tasks"]
    if project:
        patterns.append(f"{KEY_PREFIX}:{project}:*:stream:failed")
        patterns.append(f"{KEY_PREFIX}:{project}:*:stream:tasks")
        patterns.append(f"{KEY_PREFIX}:{project}:stream:failed")
        patterns.append(f"{KEY_PREFIX}:{project}:stream:tasks")
    for pattern in patterns:
        for key in _scan_keys(client, pattern):
            parsed = _parse_stream_key(key)
            if parsed is None:
                continue
            p, s = parsed
            if project and p != project:
                continue
            if spider and s != spider:
                continue
            if (p, s) not in seen:
                seen.append((p, s))
    seen.sort(key=lambda x: (x[0], x[1] or ""))
    items = [stream_stats(client, p, s) for p, s in seen]
    return {
        "items": items,
        "streams": items,
        "groups": items,
        "total_dead": sum(i["dead_count"] for i in items),
        "total_tasks": sum(i["task_count"] for i in items),
        "total_pending": sum(i["pending"] for i in items),
    }


def list_messages(client, project: str, spider: Optional[str], *, skip: int = 0, limit: int = 20) -> dict:
    project, spider = validate_scope(project, spider)
    skip = max(0, int(skip or 0))
    limit = max(1, min(int(limit or 20), MAX_LIMIT))
    keys = keys_for(project, spider)
    total = _xlen(client, keys["dead"])
    rows: List[Tuple[Any, Any]] = []
    if total > 0:
        rows = client.xrevrange(keys["dead"], max="+", min="-", count=skip + limit) or []
    page = rows[skip:skip + limit]
    return {
        "project": project,
        "spider": spider,
        "total": total,
        "skip": skip,
        "limit": limit,
        "items": [serialize_message(mid, fields) for mid, fields in page],
    }


def _prepare_retry_fields(fields: Any) -> Dict[Any, Any]:
    """与 Crawlo dead-letter retry 相同：去掉死信元数据、retry_count 置 0（保留原 key 类型）。"""
    items = fields.items() if isinstance(fields, dict) else fields
    raw_items = list(items)
    use_bytes = any(isinstance(k, (bytes, bytearray)) for k, _ in raw_items)
    drop = {(_b(name) if use_bytes else name) for name in DEAD_FIELDS}
    new_fields: Dict[Any, Any] = {}
    for k, v in raw_items:
        if k in drop or _s(k) in DEAD_FIELDS:
            continue
        new_fields[k] = v
    new_fields[_b("retry_count") if use_bytes else "retry_count"] = _b("0") if use_bytes else "0"
    return new_fields


def _fetch_messages(client, dead_key: str, ids: Optional[Iterable[str]], limit: int) -> List[Tuple[Any, Any]]:
    if ids:
        out = []
        seen = set()
        for raw_id in ids:
            mid = str(raw_id or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            try:
                rows = client.xrange(dead_key, min=mid, max=mid, count=1) or []
            except Exception:
                rows = []
            if rows:
                out.append(rows[0])
        return out
    rows = client.xrevrange(dead_key, max="+", min="-", count=limit) or []
    return list(rows)


def retry_messages(client, project: str, spider: Optional[str], *,
                   ids: Optional[Iterable[str]] = None,
                   limit: int = DEFAULT_RETRY_LIMIT) -> dict:
    """把死信重新投递到主任务流（同 `crawlo dead-letter retry` 的 Redis 操作）。"""
    project, spider = validate_scope(project, spider)
    limit = max(1, min(int(limit or DEFAULT_RETRY_LIMIT), MAX_LIMIT))
    keys = keys_for(project, spider)
    dead_key, tasks_key = keys["dead"], keys["tasks"]
    messages = _fetch_messages(client, dead_key, ids, limit)
    moved_ids: List[str] = []
    for msg_id, fields in messages:
        new_fields = _prepare_retry_fields(fields)
        client.xadd(tasks_key, new_fields, maxlen=RETRY_MAXLEN, approximate=True)
        client.xdel(dead_key, msg_id)
        moved_ids.append(_msg_id(msg_id))
    return {
        "project": project,
        "spider": spider,
        "moved": len(moved_ids),
        "retried": len(moved_ids),
        "moved_ids": moved_ids,
        "remaining": _xlen(client, dead_key),
        "tasks_key": tasks_key,
    }


def discard_messages(client, project: str, spider: Optional[str], *,
                     ids: Optional[Iterable[str]] = None,
                     limit: int = DEFAULT_RETRY_LIMIT) -> dict:
    """丢弃死信（从死信流删除，不重新入队）"""
    project, spider = validate_scope(project, spider)
    limit = max(1, min(int(limit or DEFAULT_RETRY_LIMIT), MAX_LIMIT))
    keys = keys_for(project, spider)
    dead_key = keys["dead"]
    messages = _fetch_messages(client, dead_key, ids, limit)
    msg_ids = [mid for mid, _fields in messages]
    deleted = 0
    if msg_ids:
        try:
            deleted = int(client.xdel(dead_key, *msg_ids) or 0)
        except Exception:
            deleted = sum(int(client.xdel(dead_key, mid) or 0) for mid in msg_ids)
    return {
        "project": project,
        "spider": spider,
        "deleted": deleted,
        "deleted_ids": [_msg_id(m) for m in msg_ids[:deleted]] if deleted else [],
        "remaining": _xlen(client, dead_key),
    }

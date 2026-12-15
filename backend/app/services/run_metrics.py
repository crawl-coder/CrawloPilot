"""
运行指标视图（V3 计划 5.6 / 6.3）

把运行详情里的统计整理成分组结构，供任务详情页展示：

- v1（Agent 协议）运行：``task_instance.stats`` 存的是 Crawlo 1.8 统计记录的整份 stats 字典
  （键名以 Crawlo 1.8 为准，见 tests/fixtures/crawlo18_stats_record.json），这里按前缀归组；
- 旧执行器（未经 v1）的运行：``stats`` 为空，退回 ``crawlo_metrics.parse_metrics`` 解析日志末尾的结果
  与 ``task_instance`` 的冗余列（pages_crawled / items_scraped / errors_count / requests / responses）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.models import TaskInstance, TaskStatus

SUCCESS_STATUSES = (TaskStatus.SUCCESS,)

_ELAPSED_RE = re.compile(r"^([\d.]+)\s*(ms|s|秒|m|h)?$")
_STATUS_CODE_RE = re.compile(r"^response_status_code/(\d{3})$")
_CLASS_RE = re.compile(r"^response_status_code/(\dxx)$")

_PIPELINE_SUFFIXES = (
    "items_written", "items_failed", "items_collected", "success", "rows", "insert_time",
    "batch_flushed", "batch_failed", "batch_rows", "batch_success", "failed",
)
_PIPELINE_MAP = {
    "json_pipeline": "json", "json_array_pipeline": "json_array", "csv_pipeline": "csv",
    "csv_dict_pipeline": "csv_dict",
}


def _num(v, default=None):
    if isinstance(v, bool) or v is None:
        return default
    if isinstance(v, (int, float)):
        return v
    return default


def _int(v):
    n = _num(v)
    return int(n) if n is not None else None


def _ratio(a, b):
    if a is None or b is None or b == 0:
        return None
    return round(a / b, 6)


def _elapsed(v) -> Optional[float]:
    """``'7.49s'`` / ``'123ms'`` / 数字（秒）→ 秒"""
    n = _num(v)
    if n is not None:
        return float(n)
    if isinstance(v, str):
        m = _ELAPSED_RE.match(v.strip())
        if m:
            x = float(m.group(1))
            unit = m.group(2) or "s"
            return round(x / 1000.0, 3) if unit == "ms" else x
    return None


def _prefixed(stats: Dict[str, Any], prefix: str) -> Dict[str, Any]:
    out = {}
    n = len(prefix)
    for k, v in stats.items():
        if isinstance(k, str) and k.startswith(prefix):
            out[k[n:]] = v
    return out


def _error_rate(stats: Dict[str, Any]) -> Optional[float]:
    """错误率：响应错误数 / 响应数（Crawlo 1.8 的 response_status_code/error_count 与 success_count 之和）"""
    err = _num(stats.get("response_status_code/error_count"))
    ok = _num(stats.get("response_status_code/success_count"))
    if err is not None and ok is not None and (err + ok) > 0:
        return round(err / (err + ok), 6)
    errors = _num(stats.get("log_count/ERROR")) or _num(stats.get("spider_exceptions/count")) or 0
    resp = _num(stats.get("response_received_count")) or 0
    if resp:
        return round(float(errors) / float(resp), 6)
    return None


def _storage(stats: Dict[str, Any]) -> Optional[dict]:
    pipelines: Dict[str, dict] = {}
    for k, v in stats.items():
        if not isinstance(k, str) or "/" not in k:
            continue
        prefix, _, field = k.partition("/")
        if field not in _PIPELINE_SUFFIXES or _num(v) is None:
            continue
        name = _PIPELINE_MAP.get(prefix, prefix)
        pipelines.setdefault(name, {})[field] = v
    if not pipelines:
        return None
    written = 0
    failed = 0
    for p in pipelines.values():
        w = p.get("items_written", p.get("items_collected", p.get("success")))
        if isinstance(w, (int, float)):
            written += int(w)
        f = p.get("items_failed", p.get("failed", 0))
        if isinstance(f, (int, float)):
            failed += int(f)
    return {"total_written": written, "total_failed": failed, "pipelines": pipelines}


def metrics_from_stats(raw: Any) -> Optional[dict]:
    """Crawlo 1.8 统计记录（整份或其中的 stats）→ 分组指标；没有统计返回 None"""
    from app.services.agent_v1 import normalize_stats
    stats = normalize_stats(raw)
    if not stats:
        return None
    codes = {}
    classes = {}
    for k, v in stats.items():
        if not isinstance(k, str):
            continue
        m = _STATUS_CODE_RE.match(k)
        if m and _num(v) is not None:
            codes[m.group(1)] = int(v)
        mc = _CLASS_RE.match(k)
        if mc and _num(v) is not None:
            classes[mc.group(1)] = int(v)

    if codes:
        # 1.8 的统计只写出现的状态码与类；按状态码重算 x xx 分布，避免漏掉没单独记的类（如 2xx）
        classes = {}
        for code, count in codes.items():
            cls = code[0] + "xx"
            classes[cls] = classes.get(cls, 0) + count

    ignored_by_status = {}
    ignored_by_reason = {}
    for k, v in _prefixed(stats, "request_ignore_count/").items():
        if k.startswith("status_code/"):
            ignored_by_status[k[len("status_code/"):]] = v
        elif k.startswith("reason/"):
            ignored_by_reason[k[len("reason/"):]] = v

    exc_by_type = {k: v for k, v in _prefixed(stats, "spider_exceptions/").items() if k != "count"}
    dl_by_type = _prefixed(stats, "downloader/exception_type_count/")
    retries_by_error = _prefixed(stats, "download_error/")

    filtered = 0
    for key in ("MemoryFilter/filtered_count", "dedup/dropped_count", "filter/duplicate_rps"):
        n = _num(stats.get(key))
        if n is not None and key != "filter/duplicate_rps":
            filtered += int(n)

    return {
        "source": "crawlo_stats",
        "result": {
            "reason": stats.get("reason"),
            "items": _int(stats.get("item_successful_count", stats.get("items_scraped"))),
            "items_dropped": _int(stats.get("item_discard_count")),
            "items_error": _int(stats.get("item_error_count")),
            "elapsed_seconds": _elapsed(stats.get("elapsed_time")),
            "items_per_minute": _num(stats.get("items_per_minute")),
            "pages_per_minute": _num(stats.get("pages_per_minute")),
            "start_time": stats.get("start_time"),
            "end_time": stats.get("end_time"),
        },
        "requests": {
            "scheduled": _int(stats.get("request_scheduler_count")),
            "responses": _int(stats.get("response_received_count")),
            "bytes": _int(stats.get("response_total_bytes")),
            "retries": _int(stats.get("retry_count")),
            "max_concurrency": _num(stats.get("max_concurrent_seen")),
            "concurrency_limit": _num(stats.get("concurrency_limit")),
            "concurrency_utilization": _num(stats.get("concurrency_utilization")),
        },
        "status_codes": {
            "codes": codes,
            "classes": classes,
            "success": _int(stats.get("response_status_code/success_count")),
            "error": _int(stats.get("response_status_code/error_count")),
        },
        "download_errors": {
            "total": _int(stats.get("downloader/exception_count")),
            "failed_urls": _int(stats.get("downloader/failed_urls_count")),
            "by_type": dl_by_type,
            "retries_by_error": retries_by_error,
        },
        "dedup_filter": {
            "new": _int(stats.get("dedup/new_count")),
            "filtered": filtered,
            "dropped": _int(stats.get("dedup/dropped_count")),
            "ignored": _int(stats.get("request_ignore_count")),
            "offsite": _int(stats.get("offsite_request_count")),
            "ignored_by_status": ignored_by_status,
            "ignored_by_reason": ignored_by_reason,
        },
        "queue": {
            "size": _int(stats.get("queue_size")),
            "backlog": _int(stats.get("queue/backlog")),
            "pending": _int(stats.get("queue/pending_count")),
            "enqueue_dropped": _int(stats.get("scheduler/enqueue_dropped_count")),
            "ack_failures": _int(stats.get("scheduler/ack_failure_count")),
        },
        "spider_exceptions": {
            "total": _int(stats.get("spider_exceptions/count")) or (sum(int(v) for v in exc_by_type.values()) if exc_by_type else None),
            "by_type": exc_by_type,
        },
        "health": {
            "eventloop_lag_ms": {
                "p50": _num(stats.get("resource/eventloop_lag_ms_p50")),
                "p95": _num(stats.get("resource/eventloop_lag_ms_p95")),
                "p99": _num(stats.get("resource/eventloop_lag_ms_p99")),
            },
            "downloader_p99_ms": _num(stats.get("downloader/p99_response_ms")),
            "pipeline_p99_ms": _num(stats.get("pipeline/item/p99_latency_ms")),
            "error_rate": _error_rate(stats),
        },
        "storage": _storage(stats),
    }


def metrics_from_run(run: TaskInstance, log_text: Optional[str] = None) -> dict:
    """没有 Crawlo 1.8 统计记录的运行：旧执行器用 crawlo_metrics 解析日志 + 冗余列"""
    from app.services.crawlo_metrics import parse_metrics
    parsed = parse_metrics(log_text) if log_text else None
    pages = (parsed.pages if parsed and parsed.pages else None) or run.pages_crawled or 0
    # 旧列与新列双写，但历史数据可能只有其中一组：优先非零的那个
    items = (parsed.items if parsed and parsed.items else None) or (run.items or 0) or (run.items_scraped or 0)
    errors = (parsed.errors if parsed and parsed.errors else None)
    if errors is None:
        errors = max(run.errors or 0, run.errors_count or 0)
    responses = (run.responses or 0) or pages
    requests_n = (run.requests or 0) or responses
    elapsed = float(run.duration) if run.duration is not None else None
    reason = run.finish_reason or (parsed.reason if parsed else None)
    source = "log_parse" if (parsed and (parsed.pages or parsed.items or parsed.errors)) else "columns"
    return {
        "source": source,
        "result": {
            "reason": reason, "items": items, "items_dropped": None, "items_error": None,
            "elapsed_seconds": elapsed,
            "items_per_minute": round(items * 60.0 / elapsed, 2) if elapsed else None,
            "pages_per_minute": round(responses * 60.0 / elapsed, 2) if elapsed else None,
            "start_time": run.started_at.isoformat() if run.started_at else None,
            "end_time": run.finished_at.isoformat() if run.finished_at else None,
        },
        "requests": {
            "scheduled": requests_n, "responses": responses, "bytes": run.bytes or 0, "retries": None,
            "max_concurrency": None, "concurrency_limit": None, "concurrency_utilization": None,
        },
        "status_codes": {"codes": {}, "classes": {}, "success": None, "error": None},
        "download_errors": {"total": None, "failed_urls": None, "by_type": {}, "retries_by_error": {}},
        "dedup_filter": {"new": None, "filtered": None, "dropped": None, "ignored": None, "offsite": None,
                         "ignored_by_status": {}, "ignored_by_reason": {}},
        "queue": {"size": None, "backlog": None, "pending": None, "enqueue_dropped": None, "ack_failures": None},
        "spider_exceptions": {"total": None, "by_type": {}},
        "health": {
            "eventloop_lag_ms": {"p50": None, "p95": None, "p99": None},
            "downloader_p99_ms": None, "pipeline_p99_ms": None,
            "error_rate": round(errors / requests_n, 6) if requests_n else None,
        },
        "storage": None,
    }


def build_metrics(run: TaskInstance, log_text: Optional[str] = None) -> dict:
    m = metrics_from_stats(run.stats)
    if m is not None:
        return m
    return metrics_from_run(run, log_text)


# ==================== 与上次成功运行对比 ====================

def _run_items(run: TaskInstance, metrics: Optional[dict] = None) -> Optional[int]:
    if metrics is not None:
        v = (metrics.get("result") or {}).get("items")
        if v is not None:
            return int(v)
    from app.services.agent_v1 import normalize_stats, stat_columns
    cols = stat_columns(normalize_stats(run.stats))
    if "items" in cols:
        return int(cols["items"])
    return int(run.items or 0) or int(run.items_scraped or 0)


def _run_errors(run: TaskInstance) -> int:
    return max(int(run.errors or 0), int(run.errors_count or 0))


def _run_requests(run: TaskInstance) -> int:
    from app.services.agent_v1 import normalize_stats, stat_columns
    cols = stat_columns(normalize_stats(run.stats))
    if "requests" in cols:
        return int(cols["requests"])
    return int(run.requests or 0) or int(run.responses or 0) or int(run.pages_crawled or 0)


def error_rate_of(run: TaskInstance) -> Optional[float]:
    req = _run_requests(run)
    if not req:
        return None
    return round(_run_errors(run) / req, 6)


def run_duration(run: TaskInstance, now=None) -> Optional[float]:
    if run.duration is not None:
        return float(run.duration)
    if run.started_at:
        end = run.finished_at or now
        if end:
            return round((end - run.started_at).total_seconds(), 2)
    return None


def _delta(current, previous, ratio: bool = True):
    if current is None or previous is None:
        return {"current": current, "previous": previous, "delta": None, "ratio": None}
    delta = round(current - previous, 6) if isinstance(current, float) or isinstance(previous, float) else current - previous
    if isinstance(delta, float) and delta.is_integer():
        delta = int(delta)
    r = round((current - previous) / previous, 4) if (ratio and previous) else None
    return {"current": current, "previous": previous, "delta": delta, "ratio": r}


def compare_with_previous(db, run: TaskInstance, now=None) -> Optional[dict]:
    """与同一爬虫上一次成功运行（严格更早的 id）比较条目数、时长、错误率"""
    if run.spider_id is None:
        return None
    prev = (db.query(TaskInstance)
            .filter(TaskInstance.spider_id == run.spider_id,
                    TaskInstance.id < run.id,
                    TaskInstance.status.in_(list(SUCCESS_STATUSES)))
            .order_by(TaskInstance.id.desc()).first())
    if prev is None:
        return None
    return {
        "previous_run_id": prev.id,
        "previous_finished_at": prev.finished_at.isoformat() if prev.finished_at else None,
        "items": _delta(_run_items(run), _run_items(prev)),
        "duration": _delta(run_duration(run, now), run_duration(prev, now)),
        "error_rate": _delta(error_rate_of(run), error_rate_of(prev), ratio=False),
    }


def timeline(run: TaskInstance) -> List[dict]:
    def iso(dt):
        return dt.isoformat() if dt else None
    return [
        {"key": "queued", "label": "排队", "at": iso(run.queued_at or run.created_at)},
        {"key": "claimed", "label": "领取", "at": iso(run.claimed_at)},
        {"key": "running", "label": "运行", "at": iso(run.started_at)},
        {"key": "finished", "label": "结束", "at": iso(run.finished_at)},
    ]


def spider_trend(db, spider_id: int, limit: int = 30) -> List[dict]:
    """爬虫最近 N 次运行（旧 → 新）的条目数与时长"""
    limit = max(1, min(int(limit or 30), 200))
    rows = (db.query(TaskInstance)
            .filter(TaskInstance.spider_id == spider_id)
            .order_by(TaskInstance.id.desc()).limit(limit).all())
    out = []
    for r in reversed(rows):
        out.append({
            "run_id": r.id,
            "status": r.status.value if hasattr(r.status, "value") else str(r.status),
            "trigger": r.trigger,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "items": _run_items(r),
            "duration": run_duration(r),
            "errors": _run_errors(r),
        })
    return out

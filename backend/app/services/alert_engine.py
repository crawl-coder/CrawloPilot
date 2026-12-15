"""
告警引擎（V3 P4 重做，docs/v3-refactor-plan.md 5.6）

架构：
- 事件源：event_outbox 未处理行（processed_at IS NULL，按 id 顺序、每批限制数量，
  条件 UPDATE processed_at 防多实例重复消费）；schedule_fire 新行由游标表 alert_cursor 扫描；
  长时间未成功爬虫与离线服务器由周期扫描驱动。
- 规则类型：run_failed / run_timeout / run_lost / consecutive_failures / zero_items / items_drop /
  error_rate / duration_anomaly / stale_spider / schedule_missed / node_offline / queue_backlog /
  dead_letter / runtime_alert。
  - queue_backlog：读 Crawlo 1.8 统计键 ``queue/backlog``（LogIntervalExtension 周期写入，与 ``queue_size`` 同值），
    在运行终态事件时评估（反映结束时仍积压的队列，适合发现超时 / 失败时的积压）；
  - dead_letter / runtime_alert：**暂不可用**（UNAVAILABLE_RULE_TYPES）。Crawlo 1.8 的统计里没有死信计数
    （死信只在 Redis Stream ``crawlo:{ns}:stream:failed`` 里，TaskTracker 的 dead_letter 计数不进 StatsCollector），
    平台也没有任何 ``runtime.alert`` 事件来源（Crawlo 的运行时告警直接发到其通知渠道）。创建 / 改成这两类的
    请求被拒绝；已存在的规则保留、列表标注"暂不可用"，评估逻辑保留但不会触发。
- 去重：指纹 = 规则 + 对象（爬虫 / 服务器 / 调度），同一指纹 firing 期间只累加 occurrence_count、
  更新 last_seen_at；恢复条件将记录置 resolved；冷却期内（按规则 + 对象）只累加计数不新建记录；
  静默（rule.silent_until）期间不出新记录也不发通知；服务器 admin_state=maintenance 时节点离线告警静默。
- 通知：记录产生（或恢复且 notify_on_resolve）时按规则绑定渠道写入 alert_outbox；
  发送循环逐条发送，失败按指数退避重试并记录 attempts / last_error。
- 评估与发送均在 scheduler / all 角色的后台循环中执行（app/worker.py），不阻塞 API 请求。
"""
from __future__ import annotations

import logging
import statistics
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, update

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.time_utils import cn_now
from app.models import (
    AlertChannel, AlertCursor, AlertOutbox, AlertRecord, AlertRule, AlertRuleChannel,
    AlertRuleType, AlertScopeType, AlertSeverity, EventOutbox, Project, Schedule, ScheduleFire,
    Server, Spider, TaskInstance, TaskStatus,
)

logger = logging.getLogger(__name__)

VALID_RULE_TYPES = {t.value for t in AlertRuleType}
VALID_SCOPES = {s.value for s in AlertScopeType}

RULE_TYPE_ALIASES = {
    "task_failed": "run_failed",
    "task_timeout": "run_timeout",
    "zombie_converged": "run_lost",
    "success_rate": "error_rate",
}

RUN_TERMINAL_FAILURES = {TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.LOST}

# 事件类型 → 需要评估的规则类型
EVENT_RULE_TYPES = {
    "run.success": {
        "run_failed", "run_timeout", "run_lost", "consecutive_failures", "zero_items", "items_drop",
        "error_rate", "duration_anomaly", "stale_spider", "queue_backlog", "dead_letter",
    },
    "run.failed": {
        "run_failed", "consecutive_failures", "error_rate", "duration_anomaly",
        "queue_backlog", "dead_letter",
    },
    "run.timeout": {"run_timeout", "consecutive_failures", "duration_anomaly", "queue_backlog", "dead_letter"},
    "run.lost": {"run_lost", "consecutive_failures"},
    "run.cancelled": set(),
    "server.offline": {"node_offline"},
    "server.online": {"node_offline"},
    "schedule_fire": {"schedule_missed"},
    "runtime.alert": {"runtime_alert"},
}

EVENT_ALIASES = {
    "run.succeeded": "run.success",
    "task_failed": "run.failed",
    "task_timeout": "run.timeout",
    "zombie_converged": "run.lost",
    "node_offline": "server.offline",
    "runtime_alert": "runtime.alert",
}

# 暂不可用的规则类型 → 原因（创建 / 更新接口拒绝；列表标注）
UNAVAILABLE_RULE_TYPES = {
    "dead_letter": "Crawlo 1.8 的运行统计里没有死信计数（死信只在 Redis Stream stream:failed 中），暂不可用",
    "runtime_alert": "平台暂无 Crawlo 运行时告警事件来源（runtime.alert），暂不可用",
}

# Crawlo 1.8 队列积压统计键（crawlo/extensions/log_interval.py 写入）；后两个为旧版 / 自定义兼容键
QUEUE_BACKLOG_STAT_KEYS = ("queue/backlog", "queue_size", "queue_backlog", "pending_queue")

_initialized = False


def init_alert_engine():
    """进程初始化（幂等）。评估与发送循环由 app/worker.py 的后台任务启动。"""
    global _initialized
    if not _initialized:
        _initialized = True
        logger.info("告警引擎已就绪（由 scheduler / all 角色的周期循环评估与发送）")


def normalize_rule_type(value: Any) -> Optional[str]:
    if value is None:
        return None
    v = str(value.value if hasattr(value, "value") else value)
    v = RULE_TYPE_ALIASES.get(v, RULE_TYPE_ALIASES.get(v.lower(), v.lower()))
    return v if v in VALID_RULE_TYPES else None


def _rt(rule: AlertRule) -> str:
    return str(rule.rule_type.value if hasattr(rule.rule_type, "value") else rule.rule_type)


def _sev(sev) -> Optional[AlertSeverity]:
    if sev is None:
        return None
    if isinstance(sev, AlertSeverity):
        return sev
    try:
        return AlertSeverity(str(sev))
    except ValueError:
        return None


def _sev_value(sev) -> str:
    return sev.value if hasattr(sev, "value") else str(sev or "warning")


def _cfg(rule: AlertRule) -> Dict[str, Any]:
    return rule.config if isinstance(rule.config, dict) else {}


def _cfg_any(cfg: Dict[str, Any], keys: Tuple[str, ...], default=None):
    for k in keys:
        if k in cfg and cfg[k] is not None:
            return cfg[k]
    return default


def _cfg_int(cfg: Dict[str, Any], keys: Tuple[str, ...], default=None):
    val = _cfg_any(cfg, keys)
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _cfg_float(cfg: Dict[str, Any], keys: Tuple[str, ...], default=None):
    val = _cfg_any(cfg, keys)
    if val is None:
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _rule_cooldown(rule: AlertRule) -> int:
    val = rule.cooldown_minutes
    if val is None:
        return 30
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 30


def _normalize_event_type(value: Any) -> str:
    v = str(value or "")
    if v in EVENT_ALIASES:
        return EVENT_ALIASES[v]
    low = v.lower()
    if low in EVENT_ALIASES:
        return EVENT_ALIASES[low]
    # 兼容 run.state 格式（run_state.transition 写的是 run.<status>）
    if low.startswith("run."):
        tail = low[4:]
        return {"succeeded": "run.success", "success": "run.success", "failed": "run.failed",
                "timeout": "run.timeout", "lost": "run.lost", "cancelled": "run.cancelled"}.get(
            tail, low)
    return low


# ==================== 作用域匹配 ====================

def _scope_type(rule: AlertRule) -> str:
    st = str(rule.scope_type or "")
    if st in VALID_SCOPES:
        return st
    if rule.spider_id is not None:
        return "spider"
    if rule.project_id is not None:
        return "project"
    return "team"


def _scope_ref(rule: AlertRule) -> Dict[str, Any]:
    return rule.scope_ref if isinstance(rule.scope_ref, dict) else {}


def _rule_matches_ctx(rule: AlertRule, ctx: Dict[str, Any]) -> bool:
    rule_team = rule.team_id
    ctx_team = ctx.get("team_id")
    if rule_team is not None and ctx_team is not None and int(rule_team) != int(ctx_team):
        return False
    if rule_team is not None and ctx_team is None:
        return False
    st = _scope_type(rule)
    ref = _scope_ref(rule)
    if st == "spider":
        sid = ref.get("spider_id", rule.spider_id)
        return sid is not None and ctx.get("spider_id") is not None and int(sid) == int(ctx["spider_id"])
    if st == "project":
        pid = ref.get("project_id", rule.project_id)
        return pid is not None and ctx.get("project_id") is not None and int(pid) == int(ctx["project_id"])
    if st == "team":
        if rule_team is None:
            return True
        return ctx_team is not None and int(rule_team) == int(ctx_team)
    if st == "server_label":
        wanted = ref if ref else {}
        if not wanted:
            return ctx.get("server_id") is not None or ctx.get("server_labels") is not None
        labels = ctx.get("server_labels")
        if not isinstance(labels, dict):
            return False
        return all(str(labels.get(k)) == str(v) for k, v in wanted.items())
    return False


# ==================== 上下文构造 ====================

def _spider_team_id(db, spider: Optional[Spider]) -> Optional[int]:
    if spider is None:
        return None
    if spider.team_id is not None:
        return int(spider.team_id)
    if spider.project_id is not None:
        proj = db.query(Project).filter(Project.id == spider.project_id).first()
        if proj is not None and proj.team_id is not None:
            return int(proj.team_id)
    return None


def _run_ctx(db, run_id, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    run = db.query(TaskInstance).filter(TaskInstance.id == run_id).first() if run_id is not None else None
    if run is None:
        spider_id = payload.get("spider_id")
        if spider_id is None and payload.get("run_id") is None:
            return None
        return {
            "run": None, "run_id": payload.get("run_id"),
            "spider": None, "spider_id": spider_id,
            "spider_name": payload.get("target_name") or payload.get("spider_name") or "",
            "project_id": payload.get("project_id"), "team_id": payload.get("team_id"),
            "schedule_id": payload.get("schedule_id"), "server_id": payload.get("server_id"),
            "server_labels": None, "server_admin_state": None,
            "items": payload.get("items"), "stats": payload.get("stats") or {},
            "duration": payload.get("duration"), "payload": payload,
        }
    spider = run.spider if run.spider_id else None
    team_id = run.team_id
    project_id = run.project_id
    if spider is not None:
        if project_id is None:
            project_id = spider.project_id
        if team_id is None:
            team_id = _spider_team_id(db, spider)
    if team_id is None and project_id is not None:
        proj = db.query(Project).filter(Project.id == project_id).first()
        if proj is not None:
            team_id = proj.team_id
    server = None
    if run.server_id:
        server = db.query(Server).filter(Server.id == run.server_id).first()
    elif run.node_id:
        from app.models import Node
        node = db.query(Node).filter(Node.id == run.node_id).first()
        if node is not None and node.server_id:
            server = db.query(Server).filter(Server.id == node.server_id).first()
    return {
        "run": run, "run_id": run.id,
        "spider": spider, "spider_id": run.spider_id,
        "spider_name": run.spider_name or (spider.name if spider is not None else ""),
        "project_id": project_id, "team_id": team_id,
        "schedule_id": run.schedule_id, "server_id": server.id if server else run.server_id,
        "server_labels": (server.labels or {}) if server is not None else None,
        "server_admin_state": server.admin_state if server is not None else None,
        "items": run.items if run.items is not None else run.items_scraped,
        "stats": run.stats if isinstance(run.stats, dict) else {},
        "duration": float(run.duration) if run.duration is not None else _run_duration(run),
        "payload": payload,
    }


def _run_duration(run: TaskInstance) -> Optional[float]:
    if run.duration is not None:
        try:
            return float(run.duration)
        except (TypeError, ValueError):
            pass
    if run.started_at and run.finished_at:
        return max((run.finished_at - run.started_at).total_seconds(), 0.0)
    return None


def _server_ctx(db, server_id, payload: Dict[str, Any]) -> Dict[str, Any]:
    server = db.query(Server).filter(Server.id == server_id).first() if server_id is not None else None
    name = payload.get("name") or payload.get("target_name")
    if server is not None:
        name = server.name
    return {
        "run": None, "run_id": None, "spider": None, "spider_id": None, "spider_name": "",
        "project_id": None, "team_id": server.team_id if server is not None else payload.get("team_id"),
        "schedule_id": None,
        "server": server, "server_id": server.id if server is not None else server_id,
        "server_name": name or "",
        "server_labels": (server.labels or {}) if server is not None else payload.get("labels"),
        "server_admin_state": server.admin_state if server is not None else payload.get("admin_state"),
        "server_agent_state": server.agent_state if server is not None else payload.get("agent_state"),
        "server_last_heartbeat_at": server.last_heartbeat_at if server is not None else payload.get("last_heartbeat_at"),
        "payload": payload,
    }


def _schedule_ctx(db, schedule_id, payload: Dict[str, Any]) -> Dict[str, Any]:
    sched = db.query(Schedule).filter(Schedule.id == schedule_id).first() if schedule_id is not None else None
    team_id = None
    project_id = payload.get("project_id")
    spider_id = payload.get("spider_id")
    name = payload.get("schedule_name") or ""
    if sched is not None:
        project_id = sched.project_id
        spider_id = sched.spider_id
        name = sched.name or sched.spider_name or f"调度#{sched.id}"
        if sched.team_id is not None:
            team_id = int(sched.team_id)
        elif sched.project is not None:
            team_id = sched.project.team_id
    elif payload.get("team_id") is not None:
        team_id = payload.get("team_id")
    return {
        "run": None, "run_id": payload.get("run_id"),
        "spider": None, "spider_id": spider_id, "spider_name": name,
        "project_id": project_id, "team_id": team_id,
        "schedule_id": schedule_id, "schedule_name": name,
        "server_id": None, "server_labels": None, "server_admin_state": None,
        "payload": payload,
    }


def _spider_ctx(db, spider: Spider, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "run": None, "run_id": None,
        "spider": spider, "spider_id": spider.id, "spider_name": spider.name,
        "project_id": spider.project_id, "team_id": _spider_team_id(db, spider),
        "schedule_id": None, "server_id": None, "server_labels": None, "server_admin_state": None,
        "payload": payload or {},
    }


# ==================== 规则评估 ====================

def _record_target(rule_type: str, ctx: Dict[str, Any]) -> Tuple[Optional[int], str]:
    if rule_type == "node_offline":
        return ctx.get("server_id"), ctx.get("server_name") or ""
    if rule_type == "schedule_missed":
        return ctx.get("schedule_id"), ctx.get("schedule_name") or ""
    if rule_type == "stale_spider":
        return ctx.get("spider_id"), ctx.get("spider_name") or ""
    if rule_type == "runtime_alert":
        payload = ctx.get("payload") or {}
        if payload.get("target_id") is not None or payload.get("target_name"):
            return payload.get("target_id"), payload.get("target_name") or ""
        if ctx.get("spider_id") is not None:
            return ctx.get("spider_id"), ctx.get("spider_name") or ""
        if ctx.get("server_id") is not None:
            return ctx.get("server_id"), ctx.get("server_name") or ""
        return ctx.get("run_id"), ctx.get("spider_name") or ""
    if ctx.get("spider_id") is not None:
        return ctx.get("spider_id"), ctx.get("spider_name") or ""
    return ctx.get("run_id"), ctx.get("spider_name") or ""


def _record_object_key(rule_type: str, ctx: Dict[str, Any], target_id, target_name) -> str:
    if rule_type == "node_offline":
        return f"server:{target_id if target_id is not None else (target_name or 'unknown')}"
    if rule_type == "schedule_missed":
        return f"schedule:{target_id if target_id is not None else (target_name or 'unknown')}"
    if rule_type == "stale_spider":
        return f"spider:{target_id}"
    if rule_type == "runtime_alert":
        payload = ctx.get("payload") or {}
        if payload.get("object_type") and payload.get("object_id") is not None:
            return f"{payload['object_type']}:{payload['object_id']}"
        if ctx.get("spider_id") is not None:
            return f"spider:{ctx['spider_id']}"
        if ctx.get("server_id") is not None:
            return f"server:{ctx['server_id']}"
        return f"run:{ctx.get('run_id') or target_name or 'runtime'}"
    if ctx.get("spider_id") is not None:
        return f"spider:{ctx['spider_id']}"
    return f"run:{ctx.get('run_id') or target_id or target_name or 'unknown'}"


def _fingerprint(rule_id: int, obj_key: str) -> str:
    return f"{int(rule_id)}:{obj_key}"[:128]


def _run_items(ctx: Dict[str, Any]) -> Optional[int]:
    run = ctx.get("run")
    if run is not None:
        val = run.items if run.items is not None else run.items_scraped
        if val is not None:
            return int(val)
    val = ctx.get("items")
    if val is not None:
        try:
            return int(val)
        except (TypeError, ValueError):
            return None
    return None


def _run_stats(ctx: Dict[str, Any]) -> Dict[str, Any]:
    run = ctx.get("run")
    if run is not None and isinstance(run.stats, dict):
        return run.stats
    stats = ctx.get("stats")
    return stats if isinstance(stats, dict) else {}


def _error_ratio(ctx: Dict[str, Any], rule: AlertRule) -> Tuple[Optional[float], str, Optional[float]]:
    stats = _run_stats(ctx)
    run = ctx.get("run")
    statuses = None
    for key in ("status_codes", "http_status_codes", "status_code_counts", "status_code_distribution",
                "http_status"):
        if isinstance(stats.get(key), dict) and stats.get(key):
            statuses = stats.get(key)
            break
    if statuses:
        total = 0
        bad = 0
        for k, v in statuses.items():
            try:
                code = int(str(k).strip().split()[0])
                cnt = int(v or 0)
            except (TypeError, ValueError):
                continue
            if cnt <= 0:
                continue
            total += cnt
            if not (200 <= code < 300):
                bad += cnt
        if total > 0:
            return bad / total * 100.0, f"{bad}/{total} 非 2xx", float(total)
    total = None
    for key in ("requests", "total_requests", "responses"):
        if stats.get(key) is not None:
            try:
                total = float(stats.get(key))
            except (TypeError, ValueError):
                total = None
            if total is not None and total > 0:
                break
    if total is None or total <= 0:
        if run is not None:
            for val in (run.requests, run.responses):
                if val:
                    total = float(val)
                    break
    errors = None
    for key in ("errors", "errors_count", "error_count"):
        if stats.get(key) is not None:
            try:
                errors = float(stats.get(key))
            except (TypeError, ValueError):
                errors = None
            break
    if errors is None:
        if run is not None:
            errors = float(run.errors or run.errors_count or 0)
        else:
            try:
                errors = float((ctx.get("payload") or {}).get("errors") or 0)
            except (TypeError, ValueError):
                errors = 0.0
    if not total or total <= 0:
        return None, "", None
    errors = errors or 0.0
    return errors / total * 100.0, f"{int(errors)}/{int(total)} 错误", total


def _consecutive_failures(db, spider_id, now, payload: Dict[str, Any]) -> int:
    if spider_id is None:
        return 0
    rows = (
        db.query(TaskInstance.status)
        .filter(
            TaskInstance.spider_id == spider_id,
            TaskInstance.status.in_([TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.TIMEOUT,
                                     TaskStatus.LOST, TaskStatus.CANCELLED]),
        )
        .order_by(func.coalesce(TaskInstance.finished_at, TaskInstance.created_at).desc(),
                  TaskInstance.id.desc())
        .limit(200)
        .all()
    )
    count = 0
    for (status,) in rows:
        s = status if isinstance(status, TaskStatus) else TaskStatus(status)
        if s in RUN_TERMINAL_FAILURES:
            count += 1
        else:
            break
    # 若当前事件尚未落到可查询的终态（极少见），把当前事件计入
    if count == 0 and payload.get("to") in ("failed", "timeout", "lost"):
        count = 1
    return count


def _evaluate_rule(db, rule: AlertRule, ctx: Dict[str, Any], now: datetime):
    """返回 (triggered, message, severity_override) 或 None（本次事件与该规则无关）。"""
    rtype = _rt(rule)
    event = ctx.get("event_type") or ""
    payload = ctx.get("payload") or {}
    cfg = _cfg(rule)
    run = ctx.get("run")
    run_id = ctx.get("run_id")
    spider_id = ctx.get("spider_id")

    if rtype == "run_failed":
        if event == "run.failed":
            err = payload.get("error_message") or (run.error_message if run is not None else None)
            return True, f"运行失败：{ctx.get('spider_name') or '-'}（run={run_id}）" + (
                f" {str(err)[:200]}" if err else ""), None
        if event == "run.success":
            return False, "最近一次运行已成功", None
        return None

    if rtype == "run_timeout":
        if event == "run.timeout":
            return True, f"运行超时：{ctx.get('spider_name') or '-'}（run={run_id}）", None
        if event == "run.success":
            return False, "最近一次运行已成功", None
        return None

    if rtype == "run_lost":
        if event == "run.lost":
            return True, f"运行丢失：{ctx.get('spider_name') or '-'}（run={run_id}）", None
        if event == "run.success":
            return False, "最近一次运行已成功", None
        return None

    if rtype == "consecutive_failures":
        n = _cfg_int(cfg, ("count", "threshold", "failures"))
        if n is None:
            n = rule.threshold if rule.threshold is not None else 3
        n = max(1, int(n))
        if event in ("run.failed", "run.timeout", "run.lost"):
            if spider_id is None:
                return None
            count = _consecutive_failures(db, spider_id, now, payload)
            if count >= n:
                return True, f"爬虫连续失败 {count} 次（阈值 {n}）", AlertSeverity.CRITICAL
            return False, f"连续失败 {count} 次，未达阈值 {n}", None
        if event == "run.success":
            return False, "成功运行已中断连续失败", None
        return None

    if rtype == "zero_items":
        if event != "run.success":
            return None
        items = _run_items(ctx)
        if items is None:
            return None
        threshold = _cfg_int(cfg, ("threshold", "max_items"), None)
        if threshold is None:
            threshold = 0
        if items <= threshold:
            return True, f"运行成功但条目数 {items} 条（阈值 ≤{threshold}）：run={run_id}", None
        return False, f"条目数 {items} 条已恢复（阈值 ≤{threshold}）", None

    if rtype == "items_drop":
        if event != "run.success":
            return None
        items = _run_items(ctx)
        if items is None:
            return None
        window = max(1, _cfg_int(cfg, ("window", "lookback", "recent_successes"), 5))
        percent = _cfg_float(cfg, ("percent", "median_percent", "threshold_percent"), 50.0)
        min_samples = max(1, _cfg_int(cfg, ("min_samples",), 1))
        if spider_id is None:
            return None
        q = db.query(TaskInstance).filter(
            TaskInstance.spider_id == spider_id,
            TaskInstance.status == TaskStatus.SUCCESS,
        )
        if run is not None:
            q = q.filter(TaskInstance.id != run.id)
        prev = q.order_by(func.coalesce(TaskInstance.finished_at, TaskInstance.created_at).desc(),
                          TaskInstance.id.desc()).limit(window).all()
        values = []
        for row in prev:
            v = row.items if row.items is not None else row.items_scraped
            if v is not None:
                values.append(float(v))
        if len(values) < min_samples:
            return None
        median = statistics.median(values)
        if median <= 0:
            return False, "近几次成功运行条目数中位数为 0，不判定下降", None
        limit_value = median * percent / 100.0
        if items < limit_value:
            return True, (f"条目数下降：本次 {items} 条，低于近 {len(values)} 次成功中位数 "
                          f"{median:g} 的 {percent:g}%（{limit_value:.1f}）"), None
        return False, f"条目数已恢复：本次 {items} 条（中位数 {median:g}）", None

    if rtype == "error_rate":
        if event not in ("run.success", "run.failed", "run.timeout"):
            return None
        ratio, detail, _total = _error_ratio(ctx, rule)
        if ratio is None:
            return None
        threshold = _cfg_float(cfg, ("threshold_percent", "percent", "threshold"))
        if threshold is None:
            threshold = float(rule.threshold) if rule.threshold is not None else 10.0
        if ratio > threshold:
            return True, f"错误率 {ratio:.1f}% 超过阈值 {threshold:g}%（{detail}）", None
        if event == "run.success":
            return False, f"错误率 {ratio:.1f}% 已恢复（阈值 {threshold:g}%）", None
        return None

    if rtype == "duration_anomaly":
        if event not in ("run.success", "run.failed", "run.timeout"):
            return None
        duration = ctx.get("duration")
        if duration is None:
            duration = _run_duration(run) if run is not None else None
        if duration is None:
            return None
        duration = float(duration)
        fixed = _cfg_float(cfg, ("max_seconds", "seconds", "max_duration_seconds"))
        mult = _cfg_float(cfg, ("multiplier", "median_multiplier", "times"))
        if fixed is None and mult is None:
            mult = 3.0
        if fixed is not None and duration > fixed:
            return True, f"运行时长 {duration:.1f}s 超过固定阈值 {fixed:g}s（run={run_id}）", None
        median_evaluable = False
        if mult is not None and spider_id is not None:
            window = max(1, _cfg_int(cfg, ("window", "lookback"), 10))
            min_samples = max(1, _cfg_int(cfg, ("min_samples",), 3))
            q = db.query(TaskInstance).filter(
                TaskInstance.spider_id == spider_id,
                TaskInstance.status.in_([TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.TIMEOUT]),
                TaskInstance.duration.isnot(None),
            )
            if run is not None:
                q = q.filter(TaskInstance.id != run.id)
            prev = q.order_by(func.coalesce(TaskInstance.finished_at, TaskInstance.created_at).desc(),
                              TaskInstance.id.desc()).limit(window).all()
            durations = [float(r.duration) for r in prev if r.duration is not None]
            if len(durations) >= min_samples:
                median_evaluable = True
                median = statistics.median(durations)
                if median > 0 and duration > median * mult:
                    return True, (f"运行时长 {duration:.1f}s 超过近 {len(durations)} 次中位数 "
                                  f"{median:.1f}s 的 {mult:g} 倍（run={run_id}）"), None
        if fixed is not None or median_evaluable:
            return False, f"运行时长 {duration:.1f}s 正常", None
        return None

    if rtype == "stale_spider":
        if event == "run.success":
            return False, "爬虫最近有成功运行", None
        if event != "stale_spider_scan":
            return None
        spider = ctx.get("spider")
        if spider_id is None:
            return None
        hours = _cfg_float(cfg, ("hours", "stale_hours", "hours_threshold"))
        if hours is None:
            hours = 24.0
        last_success = (
            db.query(func.max(func.coalesce(TaskInstance.finished_at, TaskInstance.created_at)))
            .filter(TaskInstance.spider_id == spider_id, TaskInstance.status == TaskStatus.SUCCESS)
            .scalar()
        )
        base = last_success or (spider.created_at if spider is not None else None)
        if base is None:
            return None
        cutoff = now - timedelta(hours=hours)
        if base < cutoff:
            last_txt = last_success.isoformat(sep=" ", timespec="seconds") if last_success else "从未成功"
            return True, f"爬虫已超过 {hours:g} 小时未成功运行（最近成功：{last_txt}）", None
        return False, "爬虫最近成功时间正常", None

    if rtype == "node_offline":
        server = ctx.get("server")
        admin_state = ctx.get("server_admin_state")
        if admin_state is None and server is not None:
            admin_state = server.admin_state
        if event == "server.online":
            return False, "服务器已恢复在线", None
        if admin_state == "maintenance":
            # 服务器维护中：离线类告警静默（不出新记录、不发送通知）
            return None
        if event not in ("server.offline", "node_offline_scan"):
            return None
        agent_state = ctx.get("server_agent_state")
        if event == "node_offline_scan" and agent_state is not None and agent_state != "offline":
            if agent_state == "online":
                return False, "服务器在线", None
            return None
        minutes = _cfg_float(cfg, ("minutes", "duration_minutes", "offline_minutes"), 0.0)
        if minutes is None:
            minutes = 0.0
        beat = ctx.get("server_last_heartbeat_at")
        if isinstance(beat, str):
            try:
                beat = datetime.fromisoformat(beat)
            except ValueError:
                beat = None
        if minutes > 0:
            if beat is None:
                if server is not None:
                    beat = server.last_heartbeat_at or server.updated_at or server.created_at
            if beat is None:
                return None
            elapsed = (now - beat).total_seconds() / 60.0
            if elapsed < minutes:
                return None
        name = ctx.get("server_name") or "-"
        reason = f"已离线 ≥ {minutes:g} 分钟" if minutes > 0 else "Agent 心跳超时"
        return True, f"服务器离线：{name}（{reason}）", AlertSeverity.CRITICAL

    if rtype == "schedule_missed":
        if event != "schedule_fire":
            return None
        outcome = str(payload.get("outcome") or "")
        if outcome == "created":
            return False, "调度已正常触发", None
        configured = cfg.get("outcomes")
        missed = outcome.startswith("skipped") or outcome == "failed"
        if isinstance(configured, list) and outcome in configured:
            missed = True
        if not missed:
            return None
        msg = payload.get("message") or outcome
        return True, f"调度触发异常（{outcome}）：{ctx.get('schedule_name') or '-'} {str(msg)[:200]}", None

    if rtype in ("queue_backlog", "dead_letter"):
        if not event.startswith("run."):
            return None
        stats = _run_stats(ctx)
        if rtype == "queue_backlog":
            val = _cfg_any(stats, QUEUE_BACKLOG_STAT_KEYS)
            keys = ("threshold", "max", "max_queue_size")
            default = 100.0
            # 分布式运行的 stats 是各 worker 数值相加（agent_v1 合并），而每个 worker 报告的是同一个共享队列的
            # 长度 → 按 worker 数取平均还原
            try:
                workers = int(stats.get("worker_count") or 1) if isinstance(stats.get("worker_summary"), list) else 1
            except (TypeError, ValueError):
                workers = 1
            if val is not None and workers > 1:
                try:
                    val = float(val) / workers
                except (TypeError, ValueError):
                    pass
        else:
            val = _cfg_any(stats, ("dead_letter", "dead_letters", "dead_letter_count"))
            keys = ("threshold", "max", "max_dead_letters")
            default = 0.0
        if val is None:
            return None
        try:
            value = float(val)
        except (TypeError, ValueError):
            return None
        threshold = _cfg_float(cfg, keys, default)
        if threshold is None:
            threshold = default
        if value > threshold:
            label = "队列积压" if rtype == "queue_backlog" else "死信数量"
            return True, f"{label} {value:g} 超过阈值 {threshold:g}", None
        return False, f"{'队列积压' if rtype == 'queue_backlog' else '死信数量'} {value:g} 正常", None

    if rtype == "runtime_alert":
        if event != "runtime.alert":
            return None
        msg = payload.get("message") or payload.get("msg") or payload.get("detail") or "Crawlo 运行时告警"
        sev = _sev(payload.get("severity")) or rule.severity
        return True, str(msg)[:2000], sev

    return None


# ==================== 记录写入 / 恢复 / 通知入队 ====================

def _rule_snapshot(rule: AlertRule) -> Dict[str, Any]:
    return {
        "name": rule.name,
        "rule_type": _rt(rule),
        "severity": _sev_value(rule.severity),
        "threshold": rule.threshold,
        "window_minutes": rule.window_minutes,
        "cooldown_minutes": rule.cooldown_minutes,
        "scope_type": _scope_type(rule),
        "scope_ref": _scope_ref(rule),
        "config": _cfg(rule),
    }


def _iso(dt) -> Optional[str]:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.isoformat(sep=" ", timespec="seconds")
    return str(dt)


def _build_outbox_payload(rule: Optional[AlertRule], record: AlertRecord, event: str, now: datetime) -> Dict[str, Any]:
    snapshot = record.rule_snapshot if isinstance(record.rule_snapshot, dict) else {}
    rule_name = rule.name if rule is not None else snapshot.get("name")
    rule_type = _rt(rule) if rule is not None else (snapshot.get("rule_type") or record.event_type)
    severity = _sev_value(record.severity if record.severity is not None else
                          (rule.severity if rule is not None else AlertSeverity.WARNING))
    return {
        "event": event,
        "record_id": record.id,
        "rule_id": record.rule_id,
        "rule_name": rule_name,
        "rule_type": rule_type,
        "event_type": record.event_type,
        "severity": severity,
        "status": record.status or ("resolved" if event == "resolved" else "firing"),
        "target_id": record.target_id,
        "target_name": record.target_name,
        "message": record.message,
        "occurrence_count": record.occurrence_count,
        "first_seen_at": _iso(record.first_seen_at or record.created_at),
        "last_seen_at": _iso(record.last_seen_at or record.created_at),
        "resolved_at": _iso(record.resolved_at),
        "created_at": _iso(record.created_at),
        "occurred_at": _iso(now),
        "rule_snapshot": snapshot or (_rule_snapshot(rule) if rule is not None else {}),
    }


def _bound_channels(db, rule_id: int) -> List[AlertChannel]:
    return (
        db.query(AlertChannel)
        .join(AlertRuleChannel, AlertRuleChannel.channel_id == AlertChannel.id)
        .filter(AlertRuleChannel.rule_id == rule_id, AlertChannel.enabled == True)  # noqa: E712
        .order_by(AlertChannel.id)
        .all()
    )


def _enqueue_notifications(db, rule: AlertRule, record: AlertRecord, event: str, now: datetime) -> int:
    channels = _bound_channels(db, rule.id)
    count = 0
    for ch in channels:
        payload = _build_outbox_payload(rule, record, event, now)
        db.add(AlertOutbox(
            record_id=record.id, channel_id=ch.id, payload=payload, status="pending",
            attempts=0, next_attempt_at=None, created_at=now,
        ))
        count += 1
    return count


def resolve_record(db, record: AlertRecord, *, resolved_by: Optional[int] = None,
                   now: Optional[datetime] = None, notify: bool = True) -> bool:
    """把记录置为 resolved（手动解决或自动恢复共用）。返回是否发生了状态变化。"""
    now = now or cn_now()
    if record.status == "resolved":
        return False
    record.status = "resolved"
    record.resolved_at = now
    record.resolved_by = resolved_by
    if notify:
        rule = db.query(AlertRule).filter(AlertRule.id == record.rule_id).first()
        if rule is not None and rule.notify_on_resolve:
            _enqueue_notifications(db, rule, record, "resolved", now)
    return True


def _apply_rule_result(db, rule: AlertRule, ctx: Dict[str, Any], triggered: bool, message: str,
                       severity_override, now: datetime) -> Dict[str, Any]:
    rtype = _rt(rule)
    target_id, target_name = _record_target(rtype, ctx)
    obj_key = _record_object_key(rtype, ctx, target_id, target_name)
    fp = _fingerprint(rule.id, obj_key)

    if triggered:
        existing = (
            db.query(AlertRecord)
            .filter(AlertRecord.fingerprint == fp, AlertRecord.status == "firing")
            .order_by(AlertRecord.id.desc())
            .first()
        )
        severity = _sev(severity_override) or _sev(rule.severity) or AlertSeverity.WARNING
        if existing is not None:
            existing.occurrence_count = (existing.occurrence_count or 1) + 1
            existing.last_seen_at = now
            existing.message = message
            existing.severity = severity
            if target_name:
                existing.target_name = target_name
            return {"action": "updated", "record_id": existing.id, "fingerprint": fp}

        silent = rule.silent_until is not None and rule.silent_until > now
        if silent:
            return {"action": "silenced", "fingerprint": fp}

        cooldown = _rule_cooldown(rule)
        recent = None
        if cooldown > 0:
            cutoff = now - timedelta(minutes=cooldown)
            recent = (
                db.query(AlertRecord)
                .filter(
                    AlertRecord.fingerprint == fp,
                    func.coalesce(AlertRecord.last_seen_at, AlertRecord.created_at) >= cutoff,
                )
                .order_by(AlertRecord.id.desc())
                .first()
            )
            if recent is not None:
                recent.occurrence_count = (recent.occurrence_count or 1) + 1
                recent.last_seen_at = now
                return {"action": "cooldown", "record_id": recent.id, "fingerprint": fp}

        team_id = ctx.get("team_id")
        if team_id is None:
            team_id = rule.team_id
        record = AlertRecord(
            rule_id=rule.id,
            event_type=rtype,
            target_id=target_id,
            target_name=target_name,
            team_id=team_id,
            message=message,
            severity=severity,
            acknowledged=False,
            status="firing",
            fingerprint=fp,
            occurrence_count=1,
            first_seen_at=now,
            last_seen_at=now,
            rule_snapshot=_rule_snapshot(rule),
            created_at=now,
        )
        db.add(record)
        db.flush()
        enqueued = _enqueue_notifications(db, rule, record, "firing", now)
        logger.warning(f"告警触发: rule={rule.name} type={rtype} target={target_name} fp={fp}")
        return {"action": "fired", "record_id": record.id, "fingerprint": fp, "notifications": enqueued}

    # 恢复：同一指纹 firing 记录置 resolved
    firing = (
        db.query(AlertRecord)
        .filter(AlertRecord.fingerprint == fp, AlertRecord.status == "firing")
        .all()
    )
    resolved_ids = []
    for rec in firing:
        if resolve_record(db, rec, resolved_by=None, now=now, notify=True):
            resolved_ids.append(rec.id)
    if resolved_ids:
        return {"action": "resolved", "record_ids": resolved_ids, "fingerprint": fp}
    return {"action": "noop", "fingerprint": fp}


def _evaluate_for_ctx(db, event_type: str, ctx: Dict[str, Any], now: datetime,
                      candidate_types: Optional[set] = None) -> List[Dict[str, Any]]:
    ctx = dict(ctx)
    ctx["event_type"] = event_type
    types = candidate_types if candidate_types is not None else EVENT_RULE_TYPES.get(event_type, set())
    if not types:
        return []
    rules = (
        db.query(AlertRule)
        .filter(AlertRule.enabled == True, AlertRule.rule_type.in_(list(types)))  # noqa: E712
        .order_by(AlertRule.id)
        .all()
    )
    results = []
    for rule in rules:
        if normalize_rule_type(rule.rule_type) not in types:
            continue
        if not _rule_matches_ctx(rule, ctx):
            continue
        try:
            with db.begin_nested():
                ev = _evaluate_rule(db, rule, ctx, now)
                if ev is None:
                    continue
                triggered, message, sev = ev
                outcome = _apply_rule_result(db, rule, ctx, bool(triggered), message, sev, now)
                outcome["rule_id"] = rule.id
                results.append(outcome)
        except Exception as e:  # 单条规则失败不影响同事件其他规则
            logger.error(f"规则 {rule.id}（{rule.rule_type}）评估失败: {e}", exc_info=True)
    return results


def _process_event(db, event_type: str, payload: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    etype = _normalize_event_type(event_type)
    payload = payload if isinstance(payload, dict) else {}
    if etype in ("run.success", "run.failed", "run.timeout", "run.lost", "run.cancelled"):
        run_id = payload.get("run_id")
        if run_id is None:
            return []
        ctx = _run_ctx(db, run_id, payload)
        if ctx is None:
            return []
        return _evaluate_for_ctx(db, etype, ctx, now)
    if etype in ("server.offline", "server.online"):
        server_id = payload.get("server_id") or payload.get("target_id")
        ctx = _server_ctx(db, server_id, payload)
        # server.offline 事件也可能缺少 server_id 但带 name
        if ctx.get("server") is None and server_id is None and not payload.get("name"):
            return []
        return _evaluate_for_ctx(db, etype, ctx, now)
    if etype == "runtime.alert":
        # runtime.alert 可带 run_id / spider_id / server_id
        if payload.get("run_id") is not None:
            ctx = _run_ctx(db, payload.get("run_id"), payload)
        elif payload.get("server_id") is not None:
            ctx = _server_ctx(db, payload.get("server_id"), payload)
        elif payload.get("spider_id") is not None:
            spider = db.query(Spider).filter(Spider.id == payload.get("spider_id")).first()
            ctx = _spider_ctx(db, spider, payload) if spider is not None else None
        else:
            ctx = {
                "run": None, "run_id": None, "spider": None, "spider_id": None, "spider_name": "",
                "project_id": payload.get("project_id"), "team_id": payload.get("team_id"),
                "schedule_id": None, "server_id": None, "server_labels": None,
                "server_admin_state": None, "payload": payload,
            }
        if ctx is None:
            return []
        return _evaluate_for_ctx(db, etype, ctx, now)
    return []


# ==================== 周期扫描 ====================

def process_pending_events(db=None, now: Optional[datetime] = None, limit: Optional[int] = None) -> Dict[str, Any]:
    """消费 event_outbox 未处理事件（按 id 顺序、每批 limit、条件 UPDATE 防重）。"""
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    limit = int(limit or settings.ALERT_EVENT_BATCH_SIZE)
    stats = {"processed": 0, "errors": 0, "results": []}
    try:
        ids = [
            r[0] for r in (
                db.query(EventOutbox.id)
                .filter(EventOutbox.processed_at.is_(None))
                .order_by(EventOutbox.id)
                .limit(max(1, limit))
                .all()
            )
        ]
        for eid in ids:
            try:
                res = db.execute(
                    update(EventOutbox)
                    .where(EventOutbox.id == eid, EventOutbox.processed_at.is_(None))
                    .values(processed_at=now)
                    .execution_options(synchronize_session=False)
                )
                if not res.rowcount:
                    db.rollback()
                    continue
                row = db.query(EventOutbox).filter(EventOutbox.id == eid).first()
                if row is None:
                    db.rollback()
                    continue
                results = _process_event(db, row.type, row.payload or {}, now)
                db.commit()
                stats["processed"] += 1
                if results:
                    stats["results"].extend(results)
            except Exception as e:
                logger.error(f"处理事件 outbox#{eid} 失败: {e}", exc_info=True)
                db.rollback()
                stats["errors"] += 1
    finally:
        if own:
            db.close()
    return stats


def _cursor_get(db, name: str, now: datetime) -> AlertCursor:
    cursor = db.query(AlertCursor).filter(AlertCursor.name == name).first()
    if cursor is None:
        cursor = AlertCursor(name=name, last_id=0, updated_at=now)
        db.add(cursor)
        db.flush()
    return cursor


def scan_schedule_fires(db=None, now: Optional[datetime] = None, limit: int = 500) -> Dict[str, Any]:
    """扫描新的 schedule_fire 行（skipped_* / failed 触发 schedule_missed，created 触发恢复）。"""
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    stats = {"scanned": 0, "results": []}
    try:
        cursor = _cursor_get(db, "schedule_fire", now)
        last_id = int(cursor.last_id or 0)
        rows = (
            db.query(ScheduleFire)
            .filter(ScheduleFire.id > last_id)
            .order_by(ScheduleFire.id)
            .limit(max(1, limit))
            .all()
        )
        max_id = last_id
        for row in rows:
            if row.outcome == "pending":
                # 占槽标记尚未改为最终结果：游标停在它之前，下轮再扫（中断的标记由调度引擎超时补记）
                break
            ctx = _schedule_ctx(db, row.schedule_id, {
                "outcome": row.outcome,
                "message": row.message,
                "scheduled_for": _iso(row.scheduled_for),
                "fire_id": row.id,
                "run_id": row.run_id,
            })
            results = _evaluate_for_ctx(db, "schedule_fire", ctx, now)
            stats["scanned"] += 1
            if results:
                stats["results"].extend(results)
            max_id = max(max_id, int(row.id))
        if max_id != last_id:
            cursor.last_id = max_id
            cursor.updated_at = now
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()
    return stats


def scan_stale_spiders(db=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """扫描长时间未成功的爬虫（stale_spider 规则）。"""
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    stats = {"spiders": 0, "results": []}
    try:
        rules = (
            db.query(AlertRule)
            .filter(AlertRule.enabled == True, AlertRule.rule_type == "stale_spider")  # noqa: E712
            .all()
        )
        if rules:
            spiders = db.query(Spider).order_by(Spider.id).all()
            for rule in rules:
                for spider in spiders:
                    ctx = _spider_ctx(db, spider)
                    ctx["event_type"] = "stale_spider_scan"
                    if not _rule_matches_ctx(rule, ctx):
                        continue
                    try:
                        with db.begin_nested():
                            ev = _evaluate_rule(db, rule, ctx, now)
                            if ev is None:
                                continue
                            triggered, message, sev = ev
                            outcome = _apply_rule_result(db, rule, ctx, bool(triggered), message, sev, now)
                            outcome["rule_id"] = rule.id
                            stats["results"].append(outcome)
                            stats["spiders"] += 1
                    except Exception as e:
                        logger.error(f"stale_spider 规则 {rule.id} 评估失败: {e}", exc_info=True)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()
    return stats


def scan_offline_servers(db=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """扫描离线服务器（node_offline 规则；支持 N 分钟持续时间与维护中静默）。"""
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    stats = {"servers": 0, "results": []}
    try:
        rules = (
            db.query(AlertRule)
            .filter(AlertRule.enabled == True, AlertRule.rule_type == "node_offline")  # noqa: E712
            .all()
        )
        if rules:
            servers = db.query(Server).order_by(Server.id).all()
            for rule in rules:
                for server in servers:
                    ctx = _server_ctx(db, server.id, {"agent_state": server.agent_state})
                    ctx["event_type"] = "node_offline_scan"
                    if not _rule_matches_ctx(rule, ctx):
                        continue
                    try:
                        with db.begin_nested():
                            ev = _evaluate_rule(db, rule, ctx, now)
                            if ev is None:
                                continue
                            triggered, message, sev = ev
                            outcome = _apply_rule_result(db, rule, ctx, bool(triggered), message, sev, now)
                            outcome["rule_id"] = rule.id
                            stats["results"].append(outcome)
                            stats["servers"] += 1
                    except Exception as e:
                        logger.error(f"node_offline 规则 {rule.id} 评估失败: {e}", exc_info=True)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()
    return stats


# ==================== 通知发送（alert_outbox） ====================

def process_alert_outbox(db=None, now: Optional[datetime] = None, limit: Optional[int] = None,
                         sender=None) -> Dict[str, Any]:
    """发送 alert_outbox 待发通知；失败按指数退避重试，超过最大次数置 failed。"""
    from app.services import notification_service

    send = sender or notification_service.send_channel_payload
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    limit = int(limit or settings.ALERT_OUTBOX_BATCH_SIZE)
    stats = {"sent": 0, "retried": 0, "failed": 0}
    try:
        ids = [
            r[0] for r in (
                db.query(AlertOutbox.id)
                .filter(
                    AlertOutbox.status == "pending",
                    or_(AlertOutbox.next_attempt_at.is_(None), AlertOutbox.next_attempt_at <= now),
                )
                .order_by(AlertOutbox.id)
                .limit(max(1, limit))
                .all()
            )
        ]
        for oid in ids:
            res = db.execute(
                update(AlertOutbox)
                .where(AlertOutbox.id == oid, AlertOutbox.status == "pending")
                .values(status="sending")
                .execution_options(synchronize_session=False)
            )
            if not res.rowcount:
                db.rollback()
                continue
            db.commit()
            row = db.query(AlertOutbox).filter(AlertOutbox.id == oid).first()
            if row is None:
                continue
            channel = db.query(AlertChannel).filter(AlertChannel.id == row.channel_id).first()
            error = None
            if channel is None:
                error = "通知渠道不存在"
            elif not channel.enabled:
                error = "通知渠道已停用"
            else:
                try:
                    send(channel, row.payload if isinstance(row.payload, dict) else {})
                except Exception as e:
                    error = str(e) or e.__class__.__name__
            attempts = (row.attempts or 0) + 1
            row.attempts = attempts
            if error is None:
                row.status = "sent"
                row.sent_at = now
                row.last_error = None
                row.next_attempt_at = None
                stats["sent"] += 1
            else:
                row.last_error = str(error)[:2000]
                max_attempts = max(1, int(settings.ALERT_OUTBOX_MAX_ATTEMPTS))
                if attempts >= max_attempts:
                    row.status = "failed"
                    row.next_attempt_at = None
                    stats["failed"] += 1
                else:
                    base = max(0, int(settings.ALERT_OUTBOX_RETRY_BASE_SECONDS))
                    cap = max(base, int(settings.ALERT_OUTBOX_RETRY_MAX_SECONDS))
                    backoff = min(base * (2 ** (attempts - 1)), cap) if base > 0 else 0
                    row.status = "pending"
                    row.next_attempt_at = now + timedelta(seconds=backoff)
                    stats["retried"] += 1
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()
    return stats


# ==================== 周期入口 ====================

def tick(db=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """告警引擎一轮：消费事件 → 扫描调度/爬虫/服务器 → 发送通知。"""
    own = db is None
    db = db or SessionLocal()
    now = now or cn_now()
    try:
        return {
            "events": process_pending_events(db=db, now=now),
            "schedule_fires": scan_schedule_fires(db=db, now=now),
            "stale_spiders": scan_stale_spiders(db=db, now=now),
            "offline_servers": scan_offline_servers(db=db, now=now),
            "outbox": process_alert_outbox(db=db, now=now),
        }
    finally:
        if own:
            db.close()

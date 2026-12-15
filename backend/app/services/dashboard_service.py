"""
仪表盘汇总（V3 P5，docs/v3-refactor-plan.md 附录 B "仪表盘"）

GET /monitoring/dashboard 的全部计算都在这里：按团队与时间范围汇总运行、趋势、失败最多的爬虫、
长时间未成功的爬虫、服务器 / 调度 / 告警概况与最近运行。

约定：
- 时间窗口：range=24h 按小时分 24 桶（起点为当前整点往前 23 小时）；7d / 30d 按天分 7 / 30 桶
  （起点为今天 0 点往前 6 / 29 天）。汇总与趋势使用同一个窗口起点 since，保证两者口径一致。
  created_at 是北京时间 naive（cn_now），分桶在 Python 侧完成，不依赖任何方言的日期函数，
  MySQL 与 SQLite 都能执行。
- 可见范围：每个板块按自己的读权限求团队集合（运行 task:read、服务器 node:read、调度 schedule:read、
  告警 alert:read）；team_ids 为 None 表示平台管理员看全部。传 team_id 时只统计该团队（没有对应权限的
  板块为空）。
- 运行按冗余列 task_instance.team_id 过滤（创建时写入、P1 迁移已回填），可以用上
  ix_task_instance_team_created(team_id, created_at)；管理员看全部时只按 created_at 过滤。
- 成功率 = 成功 / (成功 + 失败 + 超时 + 丢失)，不含取消与未结束的运行（旧版是全量历史口径）。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import false, func
from sqlalchemy.orm import Session

from app.core.permissions import Perm, Principal
from app.core.time_utils import cn_now
from app.models import (
    AlertRecord, AlertSeverity, Project, Schedule, ScheduleFire, Server, Spider, TaskInstance, TaskStatus,
)
from app.services.run_state import LIVE_STATUSES

S = TaskStatus

RANGES = {
    # range -> (桶数, 桶宽, 是否按天)
    "24h": (24, timedelta(hours=1), False),
    "7d": (7, timedelta(days=1), True),
    "30d": (30, timedelta(days=1), True),
}
FAILED_STATUSES = (S.FAILED, S.TIMEOUT, S.LOST)
COUNTED_FOR_RATE = (S.SUCCESS, S.FAILED, S.TIMEOUT, S.LOST)
SKIPPED_OUTCOMES = ("skipped_overlap", "skipped_misfire", "skipped_retry")
TOP_FAILED_LIMIT = 10
STALE_LIMIT = 20
RECENT_RUNS_LIMIT = 10
RECENT_ALERTS_LIMIT = 5


def _status_value(v) -> Optional[str]:
    if v is None:
        return None
    return v.value if hasattr(v, "value") else str(v)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def window(range_key: str, now: Optional[datetime] = None):
    """返回 (since, 桶起点列表, 桶宽, 按天?)"""
    count, width, by_day = RANGES[range_key]
    now = now or cn_now()
    if by_day:
        last = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        last = now.replace(minute=0, second=0, microsecond=0)
    since = last - width * (count - 1)
    return since, [since + width * i for i in range(count)], width, by_day


def _team_filter(column, team_ids: Optional[Set[int]]):
    """None = 不过滤；空集合 = 恒假"""
    if team_ids is None:
        return None
    if not team_ids:
        return false()
    return column.in_(sorted(team_ids))


def _apply(query, cond):
    return query if cond is None else query.filter(cond)


def scoped_team_ids(principal: Principal, perm: str, team_id: Optional[int]) -> Optional[Set[int]]:
    """某个板块的团队范围：指定团队时只看该团队（无权则为空集合）；否则为拥有 perm 的团队，None 表示全部"""
    if team_id is not None:
        return {int(team_id)} if principal.has(perm, team_id) else set()
    return principal.team_ids_with(perm)


def _percentile(sorted_values: List[float], pct: float) -> Optional[float]:
    """最近秩法（nearest-rank）百分位"""
    if not sorted_values:
        return None
    import math
    k = max(1, math.ceil(pct / 100.0 * len(sorted_values)))
    return sorted_values[min(k, len(sorted_values)) - 1]


def _duration_of(duration, started_at, finished_at) -> Optional[float]:
    if duration is not None:
        try:
            return float(duration)
        except (TypeError, ValueError):
            pass
    if started_at and finished_at:
        return max(0.0, (finished_at - started_at).total_seconds())
    return None


def _names(db: Session, spider_ids: Iterable[int], project_ids: Iterable[int]):
    spider_ids = {int(i) for i in spider_ids if i}
    project_ids = {int(i) for i in project_ids if i}
    spiders = {}
    if spider_ids:
        for sid, name, pid in db.query(Spider.id, Spider.name, Spider.project_id).filter(Spider.id.in_(spider_ids)):
            spiders[sid] = (name, pid)
            if pid:
                project_ids.add(pid)
    projects = {}
    if project_ids:
        projects = dict(db.query(Project.id, Project.name).filter(Project.id.in_(project_ids)).all())
    return spiders, projects


# ==================== 运行：汇总 + 趋势 ====================

def _runs_section(db: Session, run_cond, since: datetime, buckets: List[datetime], width: timedelta, by_day: bool):
    rows = _apply(
        db.query(TaskInstance.created_at, TaskInstance.status, TaskInstance.items, TaskInstance.duration,
                 TaskInstance.started_at, TaskInstance.finished_at)
        .filter(TaskInstance.created_at >= since),
        run_cond,
    ).yield_per(2000)

    counts: Dict[str, int] = defaultdict(int)
    items_total = 0
    durations: List[float] = []
    trend = [{"items": 0, "total": 0, "counts": defaultdict(int)} for _ in buckets]
    for created_at, status, items, duration, started_at, finished_at in rows:
        st = _status_value(status) or "pending"
        counts[st] += 1
        n_items = int(items or 0)
        items_total += n_items
        if status in (S.SUCCESS, S.FAILED, S.TIMEOUT, S.LOST, S.CANCELLED) and started_at:
            d = _duration_of(duration, started_at, finished_at)
            if d is not None:
                durations.append(d)
        if created_at is not None:
            idx = int((created_at - since) // width)
            if 0 <= idx < len(trend):
                b = trend[idx]
                b["total"] += 1
                b["items"] += n_items
                b["counts"][st] += 1

    total = sum(counts.values())
    rate_base = sum(counts.get(s.value, 0) for s in COUNTED_FOR_RATE)
    success = counts.get(S.SUCCESS.value, 0)
    durations.sort()
    summary = {
        "total": total,
        "success": success,
        "failed": counts.get(S.FAILED.value, 0),
        "timeout": counts.get(S.TIMEOUT.value, 0),
        "lost": counts.get(S.LOST.value, 0),
        "cancelled": counts.get(S.CANCELLED.value, 0),
        "success_rate": round(success / rate_base * 100, 2) if rate_base else None,
        "items": items_total,
        "avg_duration": round(sum(durations) / len(durations), 2) if durations else None,
        "p95_duration": round(_percentile(durations, 95), 2) if durations else None,
    }
    fmt = "%Y-%m-%d" if by_day else "%Y-%m-%d %H:00"
    trend_out = []
    for start, b in zip(buckets, trend):
        c = b["counts"]
        trend_out.append({
            "start": start.isoformat(),
            "label": start.strftime(fmt),
            "total": b["total"],
            "success": c.get(S.SUCCESS.value, 0),
            "failed": c.get(S.FAILED.value, 0),
            "timeout": c.get(S.TIMEOUT.value, 0),
            "lost": c.get(S.LOST.value, 0),
            "cancelled": c.get(S.CANCELLED.value, 0),
            "other": b["total"] - sum(c.get(s.value, 0) for s in (S.SUCCESS, S.FAILED, S.TIMEOUT, S.LOST, S.CANCELLED)),
            "items": b["items"],
        })
    return summary, trend_out


def _degraded_count(db: Session, run_cond, since: datetime) -> int:
    """降级成功（分布式部分 worker 失败，stats.degraded=true）：只读 worker_count>1 的成功运行的 stats"""
    q = _apply(
        db.query(TaskInstance.stats).filter(
            TaskInstance.created_at >= since, TaskInstance.status == S.SUCCESS, TaskInstance.worker_count > 1,
        ),
        run_cond,
    )
    return sum(1 for (stats,) in q if isinstance(stats, dict) and stats.get("degraded"))


def _live_counts(db: Session, run_cond):
    """当前运行中 / 排队中（不受时间窗口限制；走 ix_task_instance_status）"""
    q = _apply(
        db.query(TaskInstance.status, func.count(TaskInstance.id))
        .filter(TaskInstance.status.in_([S.PENDING, *LIVE_STATUSES])),
        run_cond,
    ).group_by(TaskInstance.status)
    running = queued = 0
    for status, n in q:
        if status == S.PENDING:
            queued += int(n)
        else:
            running += int(n)
    return running, queued


def _top_failed(db: Session, run_cond, since: datetime) -> List[Dict[str, Any]]:
    q = _apply(
        db.query(TaskInstance.spider_id, func.count(TaskInstance.id), func.max(TaskInstance.created_at))
        .filter(TaskInstance.created_at >= since, TaskInstance.status.in_(FAILED_STATUSES),
                TaskInstance.spider_id.isnot(None)),
        run_cond,
    ).group_by(TaskInstance.spider_id).order_by(func.count(TaskInstance.id).desc(),
                                                 func.max(TaskInstance.created_at).desc())
    top = q.limit(TOP_FAILED_LIMIT).all()
    if not top:
        return []
    spiders, projects = _names(db, (r[0] for r in top), ())
    out = []
    for spider_id, n, last_at in top:
        last = (
            db.query(TaskInstance.id, TaskInstance.status, TaskInstance.failure_class, TaskInstance.created_at,
                     TaskInstance.spider_name, TaskInstance.project_id)
            .filter(TaskInstance.spider_id == spider_id, TaskInstance.created_at >= since,
                    TaskInstance.status.in_(FAILED_STATUSES))
            .order_by(TaskInstance.created_at.desc(), TaskInstance.id.desc())
            .first()
        )
        name, pid = spiders.get(spider_id, (None, None))
        pid = pid or (last.project_id if last else None)
        if pid and pid not in projects:
            projects.update(_names(db, (), [pid])[1])
        out.append({
            "spider_id": spider_id,
            "spider_name": name or (last.spider_name if last else None),
            "project_id": pid,
            "project_name": projects.get(pid),
            "failures": int(n),
            "last_failed_at": _iso(last.created_at if last else last_at),
            "last_run_id": last.id if last else None,
            "last_status": _status_value(last.status) if last else None,
            "last_failure_class": last.failure_class if last else None,
        })
    return out


def _stale_spiders(db: Session, sched_cond, since: datetime) -> List[Dict[str, Any]]:
    """有启用调度、但窗口内没有成功运行的爬虫（调度在窗口开始前就已存在，避免新建调度误报）"""
    sched_rows = _apply(
        db.query(Schedule.spider_id, func.count(Schedule.id), func.min(Schedule.created_at))
        .filter(Schedule.enabled.is_(True), Schedule.deleted_at.is_(None), Schedule.spider_id.isnot(None)),
        sched_cond,
    ).group_by(Schedule.spider_id).all()
    candidates = {sid: (int(n), first) for sid, n, first in sched_rows if first is None or first <= since}
    if not candidates:
        return []
    ok = {
        sid for (sid,) in db.query(TaskInstance.spider_id).filter(
            TaskInstance.spider_id.in_(list(candidates)), TaskInstance.status == S.SUCCESS,
            TaskInstance.created_at >= since,
        ).distinct()
    }
    stale_ids = [sid for sid in candidates if sid not in ok]
    if not stale_ids:
        return []
    last_success = dict(
        db.query(TaskInstance.spider_id, func.max(TaskInstance.finished_at))
        .filter(TaskInstance.spider_id.in_(stale_ids), TaskInstance.status == S.SUCCESS)
        .group_by(TaskInstance.spider_id).all()
    )
    last_run = {}
    for sid, created_at, status in (
        db.query(Spider.id, Spider.last_run_at, Spider.last_run_status).filter(Spider.id.in_(stale_ids))
    ):
        last_run[sid] = (created_at, status)
    spiders, projects = _names(db, stale_ids, ())
    out = []
    for sid in stale_ids:
        name, pid = spiders.get(sid, (None, None))
        lr_at, lr_status = last_run.get(sid, (None, None))
        out.append({
            "spider_id": sid,
            "spider_name": name,
            "project_id": pid,
            "project_name": projects.get(pid),
            "schedules": candidates[sid][0],
            "last_success_at": _iso(last_success.get(sid)),
            "last_run_at": _iso(lr_at),
            "last_run_status": lr_status,
        })
    # 从未成功的排最前，其余按最近成功时间升序
    out.sort(key=lambda r: (r["last_success_at"] is not None, r["last_success_at"] or "", r["spider_id"]))
    return out[:STALE_LIMIT]


def _recent_runs(db: Session, run_cond) -> List[Dict[str, Any]]:
    rows = _apply(
        db.query(TaskInstance.id, TaskInstance.spider_id, TaskInstance.spider_name, TaskInstance.project_id,
                 TaskInstance.status, TaskInstance.trigger, TaskInstance.server_id, TaskInstance.server_name,
                 TaskInstance.created_at, TaskInstance.started_at, TaskInstance.finished_at, TaskInstance.duration,
                 TaskInstance.items, TaskInstance.failure_class),
        run_cond,
    ).order_by(TaskInstance.id.desc()).limit(RECENT_RUNS_LIMIT).all()
    spiders, projects = _names(db, (r.spider_id for r in rows), (r.project_id for r in rows))
    out = []
    for r in rows:
        name, spider_pid = spiders.get(r.spider_id, (None, None))
        pid = r.project_id or spider_pid
        out.append({
            "id": r.id,
            "spider_id": r.spider_id,
            "spider_name": name or r.spider_name,
            "project_id": pid,
            "project_name": projects.get(pid),
            "status": _status_value(r.status),
            "trigger": r.trigger,
            "server_id": r.server_id,
            "server_name": r.server_name,
            "created_at": _iso(r.created_at),
            "started_at": _iso(r.started_at),
            "finished_at": _iso(r.finished_at),
            "duration": _duration_of(r.duration, r.started_at, r.finished_at) if r.finished_at else None,
            "items": int(r.items or 0),
            "failure_class": r.failure_class,
        })
    return out


# ==================== 服务器 / 调度 / 告警 ====================

def _servers_section(db: Session, team_ids: Optional[Set[int]]) -> Dict[str, Any]:
    """服务器可见范围：本团队的服务器 + 全平台共享（team_id 为空）；平台管理员看全部。
    online：agent_state 为 online / upgrading / incompatible（仍在心跳），或旧通道 status=online；
    maintenance：admin_state 不是 active（排空 / 维护 / 停用）；其余 offline。
    槽位：只统计在线且 active 的服务器容量；占用 = 这些服务器上运行中 / 已领取的运行数。"""
    from app.services.agent_v1 import server_capacity

    q = db.query(Server)
    if team_ids is not None:
        cond = Server.team_id.is_(None)
        if team_ids:
            cond = cond | Server.team_id.in_(sorted(team_ids))
        q = q.filter(cond)
    servers = q.all()
    online = offline = maintenance = incompatible = 0
    slots_total = 0
    usable_ids = []
    for s in servers:
        if s.agent_state == "incompatible":
            incompatible += 1
        if (s.admin_state or "active") != "active":
            maintenance += 1
            continue
        heartbeating = s.agent_state in ("online", "upgrading", "incompatible")
        legacy_online = s.agent_state == "never_enrolled" and _status_value(s.status) == "online"
        if heartbeating or legacy_online:
            online += 1
            if s.agent_state in ("online", "upgrading"):
                slots_total += server_capacity(s)
                usable_ids.append(s.id)
        else:
            offline += 1
    slots_used = 0
    if usable_ids:
        slots_used = db.query(func.count(TaskInstance.id)).filter(
            TaskInstance.server_id.in_(usable_ids),
            (TaskInstance.status.in_(list(LIVE_STATUSES)))
            | ((TaskInstance.status == S.PENDING) & TaskInstance.claimed_at.isnot(None)),
        ).scalar() or 0
    return {
        "total": len(servers),
        "online": online,
        "offline": offline,
        "maintenance": maintenance,
        "incompatible": incompatible,
        "slots_total": slots_total,
        "slots_used": int(slots_used),
    }


def _schedules_section(db: Session, sched_cond, since: datetime) -> Dict[str, Any]:
    base = _apply(db.query(Schedule.id).filter(Schedule.deleted_at.is_(None)), sched_cond)
    enabled = base.filter(Schedule.enabled.is_(True)).count()
    total = base.count()
    visible_ids = _apply(db.query(Schedule.id), sched_cond)
    fires = (
        db.query(ScheduleFire.outcome, func.count(ScheduleFire.id))
        .filter(ScheduleFire.created_at >= since)
    )
    if sched_cond is not None:
        fires = fires.filter(ScheduleFire.schedule_id.in_(visible_ids))
    by_outcome = {o: int(n) for o, n in fires.group_by(ScheduleFire.outcome).all()}
    return {
        "total": total,
        "enabled": enabled,
        "fires": sum(by_outcome.values()),
        "fires_skipped": sum(by_outcome.get(o, 0) for o in SKIPPED_OUTCOMES),
        "fires_failed": by_outcome.get("failed", 0),
        "fires_by_outcome": by_outcome,
    }


def _alerts_section(db: Session, team_ids: Optional[Set[int]]) -> Dict[str, Any]:
    cond = _team_filter(AlertRecord.team_id, team_ids)
    firing = {sev.value: 0 for sev in AlertSeverity}
    q = _apply(
        db.query(AlertRecord.severity, func.count(AlertRecord.id)).filter(AlertRecord.status == "firing"),
        cond,
    ).group_by(AlertRecord.severity)
    for sev, n in q:
        firing[_status_value(sev) or "warning"] = int(n)
    recent = _apply(db.query(AlertRecord), cond).order_by(
        AlertRecord.created_at.desc(), AlertRecord.id.desc()).limit(RECENT_ALERTS_LIMIT).all()
    return {
        "firing": sum(firing.values()),
        "firing_by_severity": firing,
        "recent": [{
            "id": r.id,
            "rule_id": r.rule_id,
            "rule_name": (r.rule_snapshot or {}).get("name") if isinstance(r.rule_snapshot, dict) else None,
            "event_type": r.event_type,
            "severity": _status_value(r.severity),
            "status": r.status,
            "target_id": r.target_id,
            "target_name": r.target_name,
            "team_id": r.team_id,
            "message": (r.message or "")[:300],
            "occurrence_count": r.occurrence_count,
            "created_at": _iso(r.created_at),
            "last_seen_at": _iso(r.last_seen_at),
        } for r in recent],
    }


# ==================== 入口 ====================

def build_dashboard(db: Session, principal: Principal, *, team_id: Optional[int] = None,
                    range_key: str = "24h", now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or cn_now()
    since, buckets, width, by_day = window(range_key, now)

    run_teams = scoped_team_ids(principal, Perm.TASK_READ, team_id)
    run_cond = _team_filter(TaskInstance.team_id, run_teams)

    summary, trend = _runs_section(db, run_cond, since, buckets, width, by_day)
    summary["degraded"] = _degraded_count(db, run_cond, since)
    summary["running"], summary["queued"] = _live_counts(db, run_cond)

    sched_teams = scoped_team_ids(principal, Perm.SCHEDULE_READ, team_id)
    sched_cond = None
    if sched_teams is not None:
        # 调度归属以项目为准（schedule.team_id 是冗余列，旧数据可能为空）
        sched_cond = (Schedule.project_id.in_(db.query(Project.id).filter(Project.team_id.in_(sorted(sched_teams))))
                      if sched_teams else false())

    node_teams = scoped_team_ids(principal, Perm.NODE_READ, team_id)
    alert_teams = scoped_team_ids(principal, Perm.ALERT_READ, team_id)

    return {
        "team_id": team_id,
        "range": range_key,
        "bucket": "day" if by_day else "hour",
        "since": since.isoformat(),
        "until": now.isoformat(),
        "generated_at": now.isoformat(),
        "summary": summary,
        "trend": trend,
        "top_failed_spiders": _top_failed(db, run_cond, since),
        "stale_spiders": _stale_spiders(db, sched_cond, since) if sched_teams != set() else [],
        "servers": _servers_section(db, node_teams) if node_teams != set() else None,
        "schedules": _schedules_section(db, sched_cond, since) if sched_teams != set() else None,
        "alerts": _alerts_section(db, alert_teams) if alert_teams != set() else None,
        "recent_runs": _recent_runs(db, run_cond),
    }

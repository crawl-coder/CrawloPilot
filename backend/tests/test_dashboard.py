"""
仪表盘接口（V3 P5）：GET /monitoring/dashboard?team_id=&range=24h|7d|30d

覆盖：汇总口径、分桶、Top 失败爬虫、长时间未成功、服务器 / 调度 / 告警概况、最近运行、
团队隔离、管理员全部 / 按团队过滤、range 参数校验、空数据、V2 遗留字段已删除。
"""
from datetime import datetime, timedelta

import pytest

from app.core.permissions import Principal, TeamRole
from app.core.time_utils import cn_now
from app.models import (
    AlertRecord, AlertRule, Project, Schedule, ScheduleFire, ScheduleType, Server, Spider, TaskInstance, TaskStatus,
    User,
)
from app.services import dashboard_service
from conftest import API, auth

URL = f"{API}/monitoring/dashboard"
S = TaskStatus


def _project(db, team_id, name):
    p = Project(name=name, team_id=team_id)
    db.add(p)
    db.flush()
    return p


def _spider(db, project, name):
    s = Spider(name=name, project_id=project.id, team_id=project.team_id)
    db.add(s)
    db.flush()
    return s


def _run(db, spider, status, created_at, *, items=0, duration=None, failure_class=None, server_id=None,
         stats=None, worker_count=1, claimed=False):
    started = created_at + timedelta(seconds=5) if status != S.PENDING else None
    finished = None
    if status in (S.SUCCESS, S.FAILED, S.TIMEOUT, S.LOST, S.CANCELLED):
        finished = started + timedelta(seconds=duration or 0)
    r = TaskInstance(
        team_id=spider.team_id, project_id=spider.project_id, spider_id=spider.id, spider_name=spider.name,
        status=status, created_at=created_at, started_at=started, finished_at=finished,
        duration=duration, items=items, failure_class=failure_class, server_id=server_id, stats=stats,
        worker_count=worker_count, claimed_at=created_at if claimed else None,
    )
    db.add(r)
    db.flush()
    return r


@pytest.fixture
def world(db_session, seed):
    """团队 A：两个爬虫、若干运行、一台服务器、一个启用调度、两条告警；团队 B：一个爬虫与运行、一台服务器。"""
    db = db_session
    now = cn_now()
    t = now - timedelta(minutes=1)  # 窗口内（24h 最后一桶或倒数第二桶）
    old = now - timedelta(days=3)    # 24h 窗口外、7d 窗口内

    pa = _project(db, seed["team_a"], "proj-a")
    sa1 = _spider(db, pa, "spider-a1")
    sa2 = _spider(db, pa, "spider-a2")
    pb = _project(db, seed["team_b"], "proj-b")
    sb = _spider(db, pb, "spider-b")

    srv_a = Server(name="srv-a", host="10.0.0.1", team_id=seed["team_a"], agent_state="online", slots_total=4)
    srv_shared = Server(name="srv-shared", host="10.0.0.2", team_id=None, agent_state="offline")
    srv_b = Server(name="srv-b", host="10.0.0.3", team_id=seed["team_b"], agent_state="incompatible")
    srv_m = Server(name="srv-m", host="10.0.0.4", team_id=seed["team_a"], agent_state="online",
                   admin_state="maintenance")
    db.add_all([srv_a, srv_shared, srv_b, srv_m])
    db.flush()

    # 团队 A，24h 内：3 成功、2 失败、1 超时、1 丢失、1 取消、1 运行中、1 排队
    _run(db, sa1, S.SUCCESS, t, items=10, duration=10)
    _run(db, sa1, S.SUCCESS, t, items=20, duration=20)
    _run(db, sa2, S.SUCCESS, t, items=30, duration=100, worker_count=2, stats={"degraded": True})
    _run(db, sa1, S.FAILED, t, duration=1, failure_class="env_error")
    _run(db, sa1, S.FAILED, t, duration=1, failure_class="crawl_error")
    _run(db, sa1, S.TIMEOUT, t, duration=3600, failure_class="timeout")
    _run(db, sa2, S.LOST, t, failure_class="heartbeat_lost")
    _run(db, sa2, S.CANCELLED, t)
    _run(db, sa1, S.RUNNING, t, server_id=srv_a.id)
    _run(db, sa2, S.PENDING, t)
    # 团队 A，3 天前：1 失败（只在 7d 里出现）
    _run(db, sa2, S.FAILED, old, failure_class="old_error")
    # 团队 B：2 失败、1 成功
    _run(db, sb, S.FAILED, t)
    _run(db, sb, S.FAILED, t)
    _run(db, sb, S.SUCCESS, t, items=7, duration=5)

    # 调度：spider-a3 有启用调度（2 天前建）但从未成功 → 长时间未成功；
    # spider-a2 有启用调度且 24h 内成功过；spider-a1 的调度刚建 → 都不算
    sa3 = _spider(db, pa, "spider-a3")
    sched_a = Schedule(project_id=pa.id, team_id=pa.team_id, spider_id=sa3.id, spider_name=sa3.name,
                       schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=True,
                       created_at=now - timedelta(days=2))
    sched_a2 = Schedule(project_id=pa.id, team_id=pa.team_id, spider_id=sa2.id, spider_name=sa2.name,
                        schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=True,
                        created_at=now - timedelta(days=2))
    sched_new = Schedule(project_id=pa.id, team_id=pa.team_id, spider_id=sa1.id, spider_name=sa1.name,
                         schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=True,
                         created_at=now)  # 新建调度：不算"长时间未成功"
    sched_off = Schedule(project_id=pa.id, team_id=pa.team_id, spider_id=sa3.id, spider_name=sa3.name,
                         schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=False)
    sched_b = Schedule(project_id=pb.id, team_id=pb.team_id, spider_id=sb.id, spider_name=sb.name,
                       schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=True,
                       created_at=now - timedelta(days=2))
    db.add_all([sched_a, sched_a2, sched_new, sched_off, sched_b])
    db.flush()
    db.add_all([
        ScheduleFire(schedule_id=sched_a.id, outcome="created", created_at=t),
        ScheduleFire(schedule_id=sched_a.id, outcome="skipped_overlap", created_at=t),
        ScheduleFire(schedule_id=sched_a.id, outcome="skipped_misfire", created_at=t),
        ScheduleFire(schedule_id=sched_a.id, outcome="failed", created_at=t),
        ScheduleFire(schedule_id=sched_a.id, outcome="failed", created_at=old),
        ScheduleFire(schedule_id=sched_b.id, outcome="failed", created_at=t),
    ])

    rule_a = AlertRule(name="ra", rule_type="run_failed", team_id=seed["team_a"], scope_type="team",
                       config={}, severity="critical", enabled=True)
    rule_b = AlertRule(name="rb", rule_type="run_failed", team_id=seed["team_b"], scope_type="team",
                       config={}, severity="warning", enabled=True)
    db.add_all([rule_a, rule_b])
    db.flush()
    db.add_all([
        AlertRecord(rule_id=rule_a.id, event_type="run_failed", team_id=seed["team_a"], message="a1",
                    severity="critical", status="firing", fingerprint="fa1", created_at=t,
                    rule_snapshot={"name": "ra"}),
        AlertRecord(rule_id=rule_a.id, event_type="run_failed", team_id=seed["team_a"], message="a2",
                    severity="warning", status="resolved", fingerprint="fa2", created_at=old),
        AlertRecord(rule_id=rule_b.id, event_type="run_failed", team_id=seed["team_b"], message="b1",
                    severity="warning", status="firing", fingerprint="fb1", created_at=t),
    ])
    db.commit()
    return {"sa1": sa1.id, "sa2": sa2.id, "sa3": sa3.id, "sb": sb.id, "pa": pa.id, "srv_a": srv_a.id}


def _get(client, token, **params):
    resp = client.get(URL, params=params, headers=auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_member_summary_and_isolation(client, user_token, world):
    data = _get(client, user_token)
    s = data["summary"]
    assert data["range"] == "24h" and data["bucket"] == "hour"
    assert s["total"] == 10
    assert (s["success"], s["failed"], s["timeout"], s["lost"], s["cancelled"]) == (3, 2, 1, 1, 1)
    assert s["running"] == 1 and s["queued"] == 1
    assert s["items"] == 60
    assert s["degraded"] == 1
    # 成功率 = 3 / (3+2+1+1)，不含取消与未结束
    assert s["success_rate"] == round(3 / 7 * 100, 2)
    assert s["p95_duration"] == 3600
    assert s["avg_duration"] is not None
    # V2 遗留字段已删除
    for legacy in ("deployments", "containers", "projects", "tasks", "nodes"):
        assert legacy not in data

    # 团队隔离：B 的运行不出现在 alice 的任何板块
    names = {r["spider_name"] for r in data["recent_runs"]}
    assert "spider-b" not in names and names <= {"spider-a1", "spider-a2"}
    assert all(r["spider_id"] != world["sb"] for r in data["top_failed_spiders"])
    assert data["alerts"]["firing"] == 1
    assert data["alerts"]["firing_by_severity"]["critical"] == 1
    assert {a["message"] for a in data["alerts"]["recent"]} == {"a1", "a2"}
    # 服务器：A 自有 2 台 + 共享 1 台；B 的服务器看不见
    srv = data["servers"]
    assert srv["total"] == 3 and srv["online"] == 1 and srv["offline"] == 1 and srv["maintenance"] == 1
    assert srv["incompatible"] == 0
    assert srv["slots_total"] == 4 and srv["slots_used"] == 1
    sch = data["schedules"]
    assert sch["enabled"] == 3 and sch["total"] == 4
    assert sch["fires_skipped"] == 2 and sch["fires_failed"] == 1 and sch["fires"] == 4


def test_trend_buckets(client, user_token, world):
    data = _get(client, user_token)
    trend = data["trend"]
    assert len(trend) == 24
    assert sum(b["total"] for b in trend) == 10
    assert sum(b["failed"] for b in trend) == 2
    assert sum(b["items"] for b in trend) == 60
    assert sum(b["other"] for b in trend) == 2  # 运行中 + 排队
    assert trend[0]["start"] == data["since"]

    week = _get(client, user_token, range="7d")
    assert week["bucket"] == "day" and len(week["trend"]) == 7
    assert week["summary"]["total"] == 11 and week["summary"]["failed"] == 3
    assert sum(b["total"] for b in week["trend"]) == 11
    assert len(_get(client, user_token, range="30d")["trend"]) == 30


def test_bucketing_exact(db_session, seed):
    """固定 now 精确校验分桶边界（服务层直接调用）"""
    db = db_session
    now = datetime(2026, 3, 10, 15, 30)
    p = _project(db, seed["team_a"], "p")
    sp = _spider(db, p, "s")
    _run(db, sp, S.SUCCESS, datetime(2026, 3, 9, 16, 0), items=1, duration=1)   # 24h 第一桶起点
    _run(db, sp, S.SUCCESS, datetime(2026, 3, 9, 15, 59), items=1, duration=1)  # 窗口外
    _run(db, sp, S.FAILED, datetime(2026, 3, 10, 15, 10))                       # 最后一桶
    _run(db, sp, S.FAILED, datetime(2026, 3, 4, 0, 0))                          # 7d 第一桶起点
    db.commit()
    admin = db.query(User).filter(User.id == seed["admin"]).first()
    pr = Principal(admin, db=db)

    d = dashboard_service.build_dashboard(db, pr, range_key="24h", now=now)
    assert d["since"] == "2026-03-09T16:00:00"
    assert d["trend"][0]["success"] == 1 and d["trend"][-1]["failed"] == 1
    assert d["trend"][-1]["label"] == "2026-03-10 15:00"
    assert d["summary"]["total"] == 2

    d7 = dashboard_service.build_dashboard(db, pr, range_key="7d", now=now)
    assert d7["since"] == "2026-03-04T00:00:00"
    assert d7["trend"][0]["failed"] == 1 and d7["trend"][0]["label"] == "2026-03-04"
    assert d7["trend"][5]["total"] == 2  # 3-09 两条成功
    assert d7["trend"][6]["failed"] == 1
    assert d7["summary"]["total"] == 4


def test_top_failed_and_stale(client, user_token, world):
    data = _get(client, user_token)
    top = data["top_failed_spiders"]
    assert [r["spider_name"] for r in top] == ["spider-a1", "spider-a2"]
    assert top[0]["failures"] == 3 and top[0]["project_name"] == "proj-a"
    assert top[0]["last_failure_class"] in ("env_error", "crawl_error", "timeout")
    assert top[0]["last_failed_at"] and top[0]["last_run_id"]
    assert top[1]["failures"] == 1 and top[1]["last_failure_class"] == "heartbeat_lost"

    stale = data["stale_spiders"]
    # spider-a3：有启用调度、从未成功；spider-a2 窗口内有成功；spider-a1 的调度是新建的
    assert [r["spider_name"] for r in stale] == ["spider-a3"]
    assert stale[0]["last_success_at"] is None and stale[0]["schedules"] == 1


def test_admin_all_and_team_filter(client, admin_token, world, seed):
    data = _get(client, admin_token)
    assert data["summary"]["total"] == 13
    assert data["servers"]["total"] == 4 and data["servers"]["incompatible"] == 1
    assert data["alerts"]["firing"] == 2
    assert data["schedules"]["fires_failed"] == 2

    only_b = _get(client, admin_token, team_id=seed["team_b"])
    assert only_b["team_id"] == seed["team_b"]
    assert only_b["summary"]["total"] == 3 and only_b["summary"]["failed"] == 2
    assert {r["spider_name"] for r in only_b["recent_runs"]} == {"spider-b"}
    assert only_b["servers"]["total"] == 2  # B 自有 + 共享
    assert only_b["alerts"]["firing"] == 1
    assert [r["spider_name"] for r in only_b["top_failed_spiders"]] == ["spider-b"]


def test_other_team_filter_is_404(client, user_token, user2_token, world, seed):
    assert client.get(URL, params={"team_id": seed["team_b"]}, headers=auth(user_token)).status_code == 404
    assert client.get(URL, params={"team_id": 99999}, headers=auth(user_token)).status_code == 404
    bob = _get(client, user2_token, team_id=seed["team_b"])
    assert bob["summary"]["total"] == 3
    assert _get(client, user2_token)["summary"]["total"] == 3


def test_range_validation(client, user_token, world):
    for bad in ("1h", "7", "90d", ""):
        resp = client.get(URL, params={"range": bad}, headers=auth(user_token))
        assert resp.status_code == 422, (bad, resp.text)


def test_requires_auth_and_team(client, make_member, seed):
    assert client.get(URL).status_code == 401
    _, nobody = make_member(None, None)
    assert client.get(URL, headers=auth(nobody)).status_code == 403


def test_viewer_sees_team_data(client, make_member, world, seed):
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER)
    data = _get(client, viewer)
    assert data["summary"]["total"] == 10
    assert data["servers"] is not None and data["alerts"] is not None and data["schedules"] is not None


def test_empty(client, user_token):
    data = _get(client, user_token, range="7d")
    s = data["summary"]
    assert s["total"] == 0 and s["success_rate"] is None and s["avg_duration"] is None
    assert s["p95_duration"] is None and s["running"] == 0 and s["queued"] == 0
    assert len(data["trend"]) == 7 and all(b["total"] == 0 for b in data["trend"])
    assert data["top_failed_spiders"] == [] and data["stale_spiders"] == [] and data["recent_runs"] == []
    assert data["servers"]["total"] == 0 and data["alerts"]["firing"] == 0 and data["alerts"]["recent"] == []
    assert data["schedules"]["enabled"] == 0


def test_percentile():
    assert dashboard_service._percentile([], 95) is None
    assert dashboard_service._percentile([1.0], 95) == 1.0
    assert dashboard_service._percentile([float(i) for i in range(1, 101)], 95) == 95.0

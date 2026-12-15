"""V3 P4 调度引擎：计算（时区 / 锚点）、tick 触发与错过补偿、重叠策略、失败记录、自动重试、
多实例防重（CAS / 并发 tick）、run-now、revision_policy 校验、接口。"""
import hashlib
import itertools
import threading
from datetime import datetime, timedelta

import pytest

from conftest import API, auth
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.time_utils import cn_now, utc_now, utc_to_cn_naive
from app.models import (
    CodeRevision, Node, NodeStatus, Project, Schedule, ScheduleFire, ScheduleType, Spider,
    TaskInstance, TaskStatus,
)
from app.services import schedule_engine
from app.services.schedule_engine import compute_next_fire, normalize_retry_policy

# 本模块测旧执行器 / 旧节点路径：3.0 起 LEGACY_EXECUTORS 默认关闭，这里显式开启
pytestmark = pytest.mark.usefixtures("legacy_executors")


S = TaskStatus
_SLOT_SEQ = itertools.count(1)


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def agent_node(db_session):
    node = Node(name="p4-node", host="10.0.0.44", connect_type="agent", status=NodeStatus.ONLINE,
                agent_token_hash=hashlib.sha256(("p4-node-token").encode()).hexdigest())
    db_session.add(node)
    db_session.commit()
    return node


@pytest.fixture
def coded_spider(make_spider, upload_dir):
    def _make(**fields):
        fields.setdefault("max_concurrent", 0)
        spider = make_spider(**fields)
        code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
        code.mkdir(parents=True, exist_ok=True)
        (code / "crawlo.cfg").write_text("[settings]\ndefault = app.settings\n", encoding="utf-8")
        (code / "main.py").write_text("print('ok')\n", encoding="utf-8")
        return spider
    return _make


@pytest.fixture
def schedule_factory(db_session, coded_spider, agent_node, seed):
    def _make(**fields):
        spider = fields.pop("spider", None) or coded_spider()
        values = dict(
            project_id=spider["project_id"], spider_id=spider["id"], spider_name=spider["name"],
            schedule_type=ScheduleType.INTERVAL, interval_seconds=60, node_id=agent_node.id,
            timeout_seconds=120, timezone="Asia/Shanghai", enabled=True,
            overlap_policy="skip", misfire_policy="skip", misfire_grace_seconds=3600,
            created_by=seed["admin"],
        )
        values.update(fields)
        sched = Schedule(**values)
        db_session.add(sched)
        db_session.commit()
        return sched
    return _make


def _set_due(db_session, sched, slot_utc, **extra):
    sched.next_fire_at = slot_utc
    sched.next_run_time = utc_to_cn_naive(slot_utc)
    if sched.schedule_type == ScheduleType.INTERVAL and sched.anchor_at is None:
        sched.anchor_at = slot_utc
    for k, v in extra.items():
        setattr(sched, k, v)
    db_session.commit()
    return sched


def _fires(db_session, schedule_id=None):
    db_session.expire_all()
    q = db_session.query(ScheduleFire)
    if schedule_id is not None:
        q = q.filter(ScheduleFire.schedule_id == schedule_id)
    return q.order_by(ScheduleFire.id).all()


def _runs(db_session, schedule_id=None):
    db_session.expire_all()
    q = db_session.query(TaskInstance)
    if schedule_id is not None:
        q = q.filter(TaskInstance.schedule_id == schedule_id)
    return q.order_by(TaskInstance.id).all()


def _add_active(db_session, spider, sched, status=S.RUNNING, stale=False, **fields):
    now = cn_now()
    old = now - timedelta(seconds=settings.RUN_HEARTBEAT_TIMEOUT_SECONDS + 120)
    values = dict(
        spider_id=spider["id"], spider_name=spider["name"], schedule_id=sched.id,
        status=status, attempt=1,
        created_at=old if stale else now,
    )
    if status == S.RUNNING:
        values["started_at"] = old if stale else now
        values["last_heartbeat_at"] = old if stale else now
    values.update(fields)
    run = TaskInstance(**values)
    db_session.add(run)
    db_session.commit()
    return run


@pytest.fixture
def coded_schedule(schedule_factory, coded_spider):
    def _make(**fields):
        spider = fields.pop("spider", None)
        if spider is None:
            spider = coded_spider()
        sched = schedule_factory(spider=spider, **fields)
        return sched, spider
    return _make


# ---------------------------------------------------------------------------
# 1) 触发时刻计算：cron 时区、interval 锚点、once
# ---------------------------------------------------------------------------

def test_compute_next_fire_cron_timezone():
    ny = Schedule(schedule_type=ScheduleType.CRON, cron_expr="0 9 * * *", timezone="America/New_York")
    # 2026-01-01 09:00 EST = 14:00 UTC
    assert compute_next_fire(ny, datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 1, 14, 0)
    # 严格晚于 after：正好在触发时刻时给出下一次
    assert compute_next_fire(ny, datetime(2026, 1, 1, 14, 0)) == datetime(2026, 1, 2, 14, 0)
    # 夏令时 EDT（UTC-4）：2026-07-01 09:00 = 13:00 UTC
    assert compute_next_fire(ny, datetime(2026, 7, 1, 0, 0)) == datetime(2026, 7, 1, 13, 0)

    sh = Schedule(schedule_type=ScheduleType.CRON, cron_expr="0 9 * * *", timezone="Asia/Shanghai")
    assert compute_next_fire(sh, datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 1, 1, 0)


def test_compute_next_fire_interval_anchor_no_drift():
    created_cn = datetime(2026, 1, 1, 8, 0, 0)  # 北京时间 = UTC 00:00
    base = Schedule(schedule_type=ScheduleType.INTERVAL, interval_seconds=3600, created_at=created_cn)
    # 未显式 anchor_at：回退 created_at（北京时间转 UTC）
    assert schedule_engine.interval_anchor_utc(base) == datetime(2026, 1, 1, 0, 0)
    assert compute_next_fire(base, datetime(2026, 1, 1, 0, 30)) == datetime(2026, 1, 1, 1, 0)
    assert compute_next_fire(base, datetime(2026, 1, 1, 1, 0)) == datetime(2026, 1, 1, 2, 0)

    # 显式锚点：相位固定，不随 created_at / 重启漂移
    anchored = Schedule(schedule_type=ScheduleType.INTERVAL, interval_seconds=600,
                        created_at=datetime(2030, 1, 1, 0, 0),
                        anchor_at=datetime(2026, 1, 1, 0, 15))
    assert compute_next_fire(anchored, datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 1, 0, 15)
    assert compute_next_fire(anchored, datetime(2026, 1, 1, 0, 15)) == datetime(2026, 1, 1, 0, 25)
    assert compute_next_fire(anchored, datetime(2026, 1, 1, 0, 20)) == datetime(2026, 1, 1, 0, 25)
    # 再次计算（模拟重启 / 重建）结果一致
    assert compute_next_fire(anchored, datetime(2026, 1, 1, 0, 15)) == compute_next_fire(
        anchored, datetime(2026, 1, 1, 0, 15))


def test_compute_next_fire_once():
    sched = Schedule(schedule_type=ScheduleType.ONCE, timezone="Asia/Shanghai",
                     run_at=datetime(2026, 1, 1, 9, 0, 0))  # 北京时间 → 01:00 UTC
    assert compute_next_fire(sched, datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 1, 1, 0)
    assert compute_next_fire(sched, datetime(2026, 1, 1, 1, 0)) is None


# ---------------------------------------------------------------------------
# 2) 接口：新字段、策略校验、revision_policy、preview、fires、retry_policy
# ---------------------------------------------------------------------------

def test_api_schedule_new_fields_roundtrip_and_validation(client, admin_token, schedule_factory,
                                                          coded_spider):
    spider = coded_spider()
    anchor = (utc_now() - timedelta(hours=1)).replace(microsecond=0)
    resp = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 600,
        "timezone": "UTC", "timeout_seconds": 77, "overlap_policy": "queue",
        "misfire_policy": "run_once", "misfire_grace_seconds": 120,
        "anchor_at": anchor.isoformat() + "Z", "enabled": True,
    }, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["overlap_policy"] == "queue" and body["misfire_policy"] == "run_once"
    assert body["misfire_grace_seconds"] == 120 and body["timeout_seconds"] == 77
    assert body["revision_policy"] == "follow_current" and body["pinned_revision_id"] is None
    assert body["anchor_at"].startswith(anchor.strftime("%Y-%m-%dT%H:%M:%S"))
    next_fire = datetime.fromisoformat(body["next_fire_at"].replace("Z", "+00:00"))
    # 下次触发与锚点同相位
    delta = (next_fire.replace(tzinfo=None) - anchor).total_seconds()
    assert delta > 0 and int(delta) % 600 == 0
    assert "max_concurrency" not in body

    sid = body["id"]
    resp = client.patch(f"{API}/schedules/{sid}", json={
        "overlap_policy": "allow", "misfire_policy": "skip", "misfire_grace_seconds": 0,
        "timeout_seconds": 0, "description": "x",
    }, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    patched = resp.json()
    assert patched["overlap_policy"] == "allow" and patched["misfire_policy"] == "skip"
    assert patched["misfire_grace_seconds"] == 0 and patched["timeout_seconds"] == 0

    # 只改描述不重置 next_fire_at
    before = patched["next_fire_at"]
    resp = client.patch(f"{API}/schedules/{sid}", json={"description": "y"}, headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["next_fire_at"] == before

    for bad in ({"overlap_policy": "nope"}, {"misfire_policy": "nope"},
                {"misfire_grace_seconds": -1}):
        resp = client.post(f"{API}/schedules", json={
            "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 600,
            **bad,
        }, headers=auth(admin_token))
        assert resp.status_code == 400, resp.text


def test_revision_policy_pinned_validation(client, admin_token, db_session, coded_spider, seed,
                                           make_project, schedule_factory):
    spider = coded_spider()
    rev = CodeRevision(project_id=spider["project_id"], seq=1, digest="a" * 64,
                       artifact_key="artifacts/" + "a" * 64 + ".tar.gz", source="upload",
                       status="ready")
    db_session.add(rev)
    db_session.commit()
    other = make_project()
    foreign_rev = CodeRevision(project_id=other["id"], seq=1, digest="b" * 64,
                               artifact_key="artifacts/" + "b" * 64 + ".tar.gz", source="upload",
                               status="ready")
    db_session.add(foreign_rev)
    db_session.commit()

    base = {"spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 600}
    # pinned 缺少 id
    resp = client.post(f"{API}/schedules", json={**base, "revision_policy": "pinned"},
                       headers=auth(admin_token))
    assert resp.status_code == 400
    # 不存在的版本
    resp = client.post(f"{API}/schedules", json={**base, "revision_policy": "pinned",
                                                "pinned_revision_id": 999999},
                       headers=auth(admin_token))
    assert resp.status_code == 400
    # 其他项目的版本
    resp = client.post(f"{API}/schedules", json={**base, "revision_policy": "pinned",
                                                "pinned_revision_id": foreign_rev.id},
                       headers=auth(admin_token))
    assert resp.status_code == 400
    # follow_current 却带 pinned_revision_id
    resp = client.post(f"{API}/schedules", json={**base, "pinned_revision_id": rev.id},
                       headers=auth(admin_token))
    assert resp.status_code == 400
    # 合法 pinned
    resp = client.post(f"{API}/schedules", json={**base, "revision_policy": "pinned",
                                                "pinned_revision_id": rev.id},
                       headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    sid = resp.json()["id"]
    assert resp.json()["revision_policy"] == "pinned" and resp.json()["pinned_revision_id"] == rev.id
    # 切回 follow_current 必须清空 pinned_revision_id
    resp = client.patch(f"{API}/schedules/{sid}", json={"revision_policy": "follow_current"},
                        headers=auth(admin_token))
    assert resp.status_code == 400
    resp = client.patch(f"{API}/schedules/{sid}", json={
        "revision_policy": "follow_current", "pinned_revision_id": None,
    }, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["revision_policy"] == "follow_current" and resp.json()["pinned_revision_id"] is None


def test_pinned_revision_does_not_change_run_revision_yet(client, admin_token, db_session,
                                                          coded_spider, agent_node, upload_dir, seed):
    """P4 只建列与校验：运行仍用项目当前版本（不是 pinned 版本）"""
    from app.services import code_revision as revisions

    spider = coded_spider()
    sp = db_session.get(Spider, spider["id"])
    rev1 = revisions.snapshot_spider(db_session, sp)
    code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
    (code / "main.py").write_text("print('v2')\n", encoding="utf-8")
    rev2 = revisions.snapshot_spider(db_session, sp)
    project = db_session.get(Project, spider["project_id"])
    project.current_revision_id = rev1.id
    db_session.commit()
    assert rev1.id != rev2.id

    resp = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 600,
        "revision_policy": "pinned", "pinned_revision_id": rev2.id,
    }, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    sched = db_session.get(Schedule, resp.json()["id"])
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    sched.anchor_at = slot
    _set_due(db_session, sched, slot)
    schedule_engine.tick(now=utc_now())
    db_session.expire_all()
    runs = _runs(db_session, sched.id)
    assert len(runs) == 1 and runs[0].revision_id == rev1.id  # 当前版本，而非 pinned rev2


def test_preview_endpoints_use_new_engine(client, admin_token, schedule_factory):
    sched = schedule_factory(schedule_type=ScheduleType.CRON, cron_expr="0 9 * * *",
                             timezone="America/New_York", interval_seconds=None)
    resp = client.post(f"{API}/schedules/{sched.id}/preview", json={"count": 4},
                       headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["timezone"] == "America/New_York" and len(body["runs"]) == 4
    times = [datetime.fromisoformat(x) for x in body["runs"]]
    assert all(t.hour == 9 and t.utcoffset() is not None for t in times)
    assert all(times[i + 1] - times[i] == timedelta(days=1) for i in range(3))
    # 查询参数 count 覆盖
    resp = client.post(f"{API}/schedules/{sched.id}/preview?count=2", headers=auth(admin_token))
    assert len(resp.json()["runs"]) == 2

    # 旧的 GET /preview 同样按调度时区计算
    resp = client.get(f"{API}/schedules/preview", params={
        "schedule_type": "cron", "cron_expr": "0 9 * * *", "timezone": "America/New_York",
        "count": 3,
    }, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    runs = resp.json()["runs"]
    assert len(runs) == 3
    assert all(datetime.fromisoformat(x).hour == 9 for x in runs)


def test_fires_endpoint_pagination(client, admin_token, db_session, schedule_factory):
    sched = schedule_factory()
    db_session.add_all([
        ScheduleFire(schedule_id=sched.id, scheduled_for=cn_now(), outcome="created", run_id=10,
                     attempt=1, message="ok", created_at=cn_now()),
        ScheduleFire(schedule_id=sched.id, scheduled_for=cn_now(), outcome="skipped_overlap",
                     attempt=1, message="busy", created_at=cn_now()),
        ScheduleFire(schedule_id=sched.id, scheduled_for=cn_now(), outcome="skipped_misfire",
                     attempt=None, message="late", created_at=cn_now()),
    ])
    db_session.commit()
    resp = client.get(f"{API}/schedules/{sched.id}/fires?limit=2", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 3 and len(body["items"]) == 2
    assert set(body["items"][0]) >= {"id", "created_at", "scheduled_for", "outcome", "attempt",
                                     "run_id", "message"}
    resp = client.get(f"{API}/schedules/{sched.id}/fires?skip=2&limit=2",
                      headers=auth(admin_token))
    assert len(resp.json()["items"]) == 1
    resp = client.get(f"{API}/schedules/{sched.id}/fires?outcome=skipped_misfire",
                      headers=auth(admin_token))
    assert resp.json()["total"] == 1 and resp.json()["items"][0]["message"] == "late"


def test_spider_retry_policy_validation_and_response(client, admin_token, make_project):
    project = make_project()
    resp = client.post(f"{API}/spiders", json={
        "name": "rp-1", "project_id": project["id"],
        "retry_policy": {"max_attempts": 3, "backoff_seconds": 30,
                         "retry_on": ["lost", "failed"]},
    }, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    assert resp.json()["retry_policy"] == {"max_attempts": 3, "backoff_seconds": 30,
                                           "retry_on": ["lost", "failed"]}

    # 缺省字段补默认值
    resp = client.post(f"{API}/spiders", json={
        "name": "rp-2", "project_id": project["id"], "retry_policy": {"max_attempts": 2},
    }, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    assert resp.json()["retry_policy"] == {"max_attempts": 2, "backoff_seconds": 60,
                                           "retry_on": ["lost", "env_error"]}
    sid = resp.json()["id"]

    # PATCH 更新 & 读回
    resp = client.patch(f"{API}/spiders/{sid}", json={
        "retry_policy": {"max_attempts": 5, "backoff_seconds": 0, "retry_on": []},
    }, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["retry_policy"] == {"max_attempts": 5, "backoff_seconds": 0, "retry_on": []}
    assert client.get(f"{API}/spiders/{sid}", headers=auth(admin_token)).json()["retry_policy"] == {
        "max_attempts": 5, "backoff_seconds": 0, "retry_on": []}

    for bad in ({"max_attempts": 0}, {"max_attempts": True}, {"backoff_seconds": -1},
                {"retry_on": ["bogus"]}, {"retry_on": "lost"}, {"unknown": 1},
                {"retry_on": ["failed", "failed"]} and {"retry_on": [1]}):
        resp = client.patch(f"{API}/spiders/{sid}", json={"retry_policy": bad},
                            headers=auth(admin_token))
        assert resp.status_code == 422, (bad, resp.text)
    resp = client.patch(f"{API}/spiders/{sid}", json={"retry_policy": "lost"},
                        headers=auth(admin_token))
    assert resp.status_code == 422
    # 显式 null 清除
    resp = client.patch(f"{API}/spiders/{sid}", json={"retry_policy": None},
                        headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["retry_policy"] is None


def test_normalize_retry_policy_unit():
    assert normalize_retry_policy(None) is None
    assert normalize_retry_policy({}) == {"max_attempts": 1, "backoff_seconds": 60,
                                          "retry_on": ["lost", "env_error"]}
    assert normalize_retry_policy({"retry_on": ["failed", "failed", "timeout"]})["retry_on"] == [
        "failed", "timeout"]


# ---------------------------------------------------------------------------
# 3) tick 触发、字段、schedule_fire、once、失败
# ---------------------------------------------------------------------------

def test_tick_creates_run_and_fire(db_session, coded_schedule, schedule_factory, agent_node, seed):
    sched, spider = coded_schedule(
        settings={"X": "1"}, spider_args={"a": "2"}, env={"E": "3"}, timeout_seconds=77,
        interval_seconds=60,
    )
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)

    now = utc_now()
    out = schedule_engine.tick(now=now)
    assert len(out["created"]) == 1
    run_id = out["created"][0]["run_id"]

    db_session.expire_all()
    runs = _runs(db_session, sched.id)
    assert len(runs) == 1
    run = runs[0]
    assert run.id == run_id
    assert run.trigger == "schedule" and run.schedule_id == sched.id and run.attempt == 1
    assert run.scheduled_for == utc_to_cn_naive(slot)
    assert run.timeout_seconds == 77
    assert run.settings == {"X": "1"} and run.spider_args == {"a": "2"} and run.env == {"E": "3"}
    assert run.node_id == agent_node.id and run.triggered_by == seed["admin"]

    fires = _fires(db_session, sched.id)
    assert len(fires) == 1
    fire = fires[0]
    assert fire.outcome == "created" and fire.attempt == 1 and fire.run_id == run.id
    assert fire.scheduled_for == utc_to_cn_naive(slot) and fire.created_at is not None

    sched = db_session.get(Schedule, sched.id)
    assert sched.next_fire_at == slot + timedelta(seconds=60)
    assert sched.next_run_time == utc_to_cn_naive(slot + timedelta(seconds=60))
    assert sched.last_run_task_id == run.id and sched.last_run_status == "running"
    # 累加列不再写入；接口口径从运行表聚合
    from app.services.run_counts import schedule_counts
    assert schedule_counts(db_session, [sched.id])[sched.id]["run_count"] == 1

    # 同一时刻再次 tick：下次触发未到，不重复触发
    out2 = schedule_engine.tick(now=now)
    assert out2["created"] == [] and len(_runs(db_session, sched.id)) == 1


def test_tick_skips_future_disabled_deleted(db_session, coded_schedule):
    sched, _ = coded_schedule()
    future = utc_now() + timedelta(hours=1)
    _set_due(db_session, sched, future)
    assert schedule_engine.tick()["created"] == []

    sched.enabled = False
    sched.next_fire_at = utc_now() - timedelta(seconds=1)
    db_session.commit()
    assert schedule_engine.tick()["created"] == []

    sched.enabled = True
    sched.deleted_at = cn_now()
    db_session.commit()
    assert schedule_engine.tick()["created"] == []


def test_tick_once_disables_after_fire(db_session, coded_schedule):
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    sched, _ = coded_schedule(
        schedule_type=ScheduleType.ONCE, interval_seconds=None,
        run_at=utc_to_cn_naive(slot), next_fire_at=slot, next_run_time=utc_to_cn_naive(slot),
    )
    now = utc_now()
    out = schedule_engine.tick(now=now)
    assert len(out["created"]) == 1
    db_session.expire_all()
    row = db_session.get(Schedule, sched.id)
    assert row.enabled is False and row.next_fire_at is None and row.next_run_time is None
    run = _runs(db_session, sched.id)[0]
    assert run.scheduled_for == utc_to_cn_naive(slot)


def test_tick_failure_writes_failed(db_session, coded_schedule):
    sched, spider = coded_schedule()
    sp = db_session.get(Spider, spider["id"])
    sp.status = "disabled"
    db_session.commit()
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["failed"]) == 1 and out["created"] == []
    assert _runs(db_session, sched.id) == []
    fires = _fires(db_session, sched.id)
    assert len(fires) == 1 and fires[0].outcome == "failed" and fires[0].attempt == 1
    assert "禁用" in fires[0].message
    row = db_session.get(Schedule, sched.id)
    assert row.last_run_status == "failed"
    assert row.next_fire_at == slot + timedelta(seconds=60)  # 槽位已消费，不反复失败


# ---------------------------------------------------------------------------
# 4) 重叠策略
# ---------------------------------------------------------------------------

def test_overlap_skip_same_schedule_and_same_spider_and_stale(db_session, coded_schedule,
                                                              coded_spider, schedule_factory):
    sched, spider = coded_schedule()
    _add_active(db_session, spider, sched)
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["skipped_overlap"]) == 1 and out["created"] == []
    assert len(_runs(db_session, sched.id)) == 1
    fire = _fires(db_session, sched.id)[-1]
    assert fire.outcome == "skipped_overlap" and fire.attempt == 1 and "skip" in fire.message
    assert db_session.get(Schedule, sched.id).next_fire_at > slot

    # 同爬虫另一条调度也拦截
    other, spider2 = coded_schedule(spider=spider)
    _set_due(db_session, other, slot)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["skipped_overlap"]) == 1 and out["created"] == []
    assert _runs(db_session, other.id) == []
    assert _fires(db_session, other.id)[-1].outcome == "skipped_overlap"

    # 心跳超期的僵尸不计入重叠
    stale_spider = coded_spider()
    stale_sched, _ = coded_schedule(spider=stale_spider)
    _add_active(db_session, stale_spider, stale_sched, stale=True)
    slot2 = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, stale_sched, slot2)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["created"]) == 1
    new_id = out["created"][0]["run_id"]
    assert any(r.id == new_id for r in _runs(db_session, stale_sched.id))


def test_overlap_queue_allows_one_queued(db_session, coded_schedule):
    sched, spider = coded_schedule(overlap_policy="queue")
    _add_active(db_session, spider, sched)
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["created"]) == 1
    new_run_id = out["created"][0]["run_id"]
    runs = _runs(db_session, sched.id)
    assert len(runs) == 2
    queued = [r for r in runs if r.id == new_run_id][0]
    assert queued.status == S.PENDING

    # 已有一个排队中的运行 → 下一次触发被跳过
    slot2 = utc_now().replace(microsecond=0)
    _set_due(db_session, sched, slot2)
    out = schedule_engine.tick(now=slot2 + timedelta(seconds=1))
    assert out["skipped_overlap"] and out["created"] == []
    assert len(_runs(db_session, sched.id)) == 2
    assert "queue" in _fires(db_session, sched.id)[-1].message


def test_overlap_allow_runs_parallel(db_session, coded_schedule):
    sched, spider = coded_schedule(overlap_policy="allow")
    _add_active(db_session, spider, sched)
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["created"]) == 1 and out["skipped_overlap"] == []
    assert len(_runs(db_session, sched.id)) == 2


# ---------------------------------------------------------------------------
# 5) 错过补偿
# ---------------------------------------------------------------------------

def test_misfire_skip_advances_and_records_misfire(db_session, coded_schedule, schedule_factory):
    sched, _ = coded_schedule(misfire_policy="skip", misfire_grace_seconds=3600)
    now = utc_now().replace(microsecond=0)
    slot = now - timedelta(seconds=7200)
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=now)
    assert len(out["skipped_misfire"]) == 1 and out["created"] == []
    assert _runs(db_session, sched.id) == []
    fire = _fires(db_session, sched.id)[-1]
    assert fire.outcome == "skipped_misfire" and fire.attempt is None
    assert fire.scheduled_for == utc_to_cn_naive(slot)
    row = db_session.get(Schedule, sched.id)
    assert row.next_fire_at is not None and row.next_fire_at > now
    assert row.last_run_status == "skipped"

    # 宽限期内但已错过一个周期（interval 60，slot = now-120）同样算错过
    sched2, _ = coded_schedule(misfire_policy="skip", misfire_grace_seconds=3600,
                               interval_seconds=60)
    _set_due(db_session, sched2, now - timedelta(seconds=120))
    out = schedule_engine.tick(now=now)
    assert len(out["skipped_misfire"]) == 1 and _runs(db_session, sched2.id) == []

    # once 错过 skip：停用 + 清空
    sched3, _ = coded_schedule(schedule_type=ScheduleType.ONCE, interval_seconds=None,
                               run_at=utc_to_cn_naive(now - timedelta(hours=3)),
                               misfire_policy="skip", misfire_grace_seconds=60)
    _set_due(db_session, sched3, now - timedelta(hours=3))
    out = schedule_engine.tick(now=now)
    assert len(out["skipped_misfire"]) == 1
    db_session.expire_all()
    row3 = db_session.get(Schedule, sched3.id)
    assert row3.enabled is False and row3.next_fire_at is None


def test_misfire_run_once_fires_original_slot_once(db_session, coded_schedule):
    sched, _ = coded_schedule(misfire_policy="run_once", misfire_grace_seconds=3600)
    now = utc_now().replace(microsecond=0)
    slot = now - timedelta(seconds=7200)
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=now)
    assert len(out["created"]) == 1 and out["skipped_misfire"] == []
    runs = _runs(db_session, sched.id)
    assert len(runs) == 1
    assert runs[0].scheduled_for == utc_to_cn_naive(slot)  # 取原定时刻
    fire = _fires(db_session, sched.id)[-1]
    assert fire.outcome == "created" and fire.attempt == 1 and fire.scheduled_for == utc_to_cn_naive(slot)
    assert "错过补偿" in fires_message(db_session, sched.id)
    row = db_session.get(Schedule, sched.id)
    assert row.next_fire_at > now  # 不追补中间错过的多次
    # 再次 tick 不重复补跑
    out2 = schedule_engine.tick(now=now)
    assert out2["created"] == [] and len(_runs(db_session, sched.id)) == 1


def fires_message(db_session, schedule_id):
    fires = _fires(db_session, schedule_id)
    return fires[-1].message or ""


def test_misfire_grace_exceeded_even_without_missing_next_cycle(db_session, coded_schedule):
    sched, _ = coded_schedule(interval_seconds=7200, misfire_grace_seconds=100,
                              misfire_policy="skip")
    now = utc_now().replace(microsecond=0)
    slot = now - timedelta(seconds=200)  # 未到下一周期（+7200s），但超过宽限 100s
    _set_due(db_session, sched, slot)
    out = schedule_engine.tick(now=now)
    assert len(out["skipped_misfire"]) == 1 and _runs(db_session, sched.id) == []

    # 宽限内未错过周期：正常触发
    sched2, _ = coded_schedule(interval_seconds=7200, misfire_grace_seconds=3600)
    slot2 = now - timedelta(seconds=200)
    _set_due(db_session, sched2, slot2)
    out = schedule_engine.tick(now=now)
    assert len(out["created"]) == 1 and out["skipped_misfire"] == []


# ---------------------------------------------------------------------------
# 6) run-now
# ---------------------------------------------------------------------------

def test_run_now_direct_without_touching_next_fire(client, admin_token, db_session, coded_schedule):
    sched, _ = coded_schedule()
    future = utc_now().replace(microsecond=0) + timedelta(hours=2)
    _set_due(db_session, sched, future)
    resp = client.post(f"{API}/schedules/{sched.id}/run-now", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["run_id"] == body["task_id"]
    run = db_session.get(TaskInstance, body["run_id"])
    assert run.trigger == "schedule" and run.scheduled_for is None
    assert run.schedule_id == sched.id
    fire = _fires(db_session, sched.id)[-1]
    assert fire.outcome == "created" and fire.attempt is None and fire.run_id == run.id
    db_session.expire_all()
    assert db_session.get(Schedule, sched.id).next_fire_at == future  # 不经过 next_fire


def test_run_now_overlap_blocked_409_and_allow(client, admin_token, db_session, coded_schedule):
    sched, spider = coded_schedule()
    _add_active(db_session, spider, sched)
    resp = client.post(f"{API}/schedules/{sched.id}/run-now", headers=auth(admin_token))
    assert resp.status_code == 409 and "并发守卫" in resp.json()["detail"]
    assert _fires(db_session, sched.id)[-1].outcome == "skipped_overlap"

    sched.overlap_policy = "allow"
    db_session.commit()
    resp = client.post(f"{API}/schedules/{sched.id}/run-now", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["run_id"]


# ---------------------------------------------------------------------------
# 7) 自动重试
# ---------------------------------------------------------------------------

def _fail_origin(db_session, run_id, status=S.FAILED, failure_class=None, finished_at=None):
    # 直接改终态（测试用；真实路径经 run_state.finish_run）
    db_session.query(TaskInstance).filter(TaskInstance.id == run_id).update({
        "status": status, "finished_at": finished_at or cn_now(),
        "failure_class": failure_class, "finish_reason": failure_class,
    }, synchronize_session=False)
    db_session.commit()


def test_retry_creates_next_attempt_inherits_and_backoff_max(db_session, coded_schedule):
    sched, spider = coded_schedule(interval_seconds=3600)
    sp = db_session.get(Spider, spider["id"])
    sp.retry_policy = normalize_retry_policy({
        "max_attempts": 3, "backoff_seconds": 60, "retry_on": ["lost", "env_error"]})
    db_session.commit()

    slot = utc_now().replace(microsecond=0) - timedelta(seconds=5)
    _set_due(db_session, sched, slot)
    schedule_engine.tick(now=utc_now())
    origin = _runs(db_session, sched.id)[0]
    base = utc_now().replace(microsecond=0)
    # 让下一次触发时刻在很远的未来，避免放弃重试
    sched = db_session.get(Schedule, sched.id)
    sched.next_fire_at = base + timedelta(hours=1)
    sched.next_run_time = utc_to_cn_naive(sched.next_fire_at)
    db_session.commit()
    _fail_origin(db_session, origin.id, S.FAILED, "env_error",
                 finished_at=utc_to_cn_naive(base))

    # 退避未到（30s < 60s*1）：不重试
    out = schedule_engine.retry_tick(now=base + timedelta(seconds=30))
    assert out["created"] == [] and len(_runs(db_session, sched.id)) == 1
    # 退避已过（61s >= 60s*1）：创建 attempt=2
    out = schedule_engine.retry_tick(now=base + timedelta(seconds=61))
    assert len(out["created"]) == 1
    retry_id = out["created"][0]["new_run_id"]
    retry = db_session.get(TaskInstance, retry_id)
    assert retry.trigger == "retry" and retry.retry_of_run_id == origin.id
    assert retry.attempt == 2 and retry.schedule_id == sched.id
    assert retry.scheduled_for == origin.scheduled_for
    assert retry.revision_id == origin.revision_id
    assert retry.node_id == origin.node_id and retry.target == origin.target
    assert retry.timeout_seconds == origin.timeout_seconds
    assert retry.settings == origin.settings and retry.spider_args == origin.spider_args
    assert retry.env == origin.env
    fire = _fires(db_session, sched.id)[-1]
    assert fire.outcome == "retry" and fire.attempt == 2 and fire.run_id == retry.id
    assert fire.scheduled_for == origin.scheduled_for

    # 同一槽位 attempt=2 已存在：再次 retry_tick 不会重复创建
    out = schedule_engine.retry_tick(now=base + timedelta(seconds=61))
    assert out["created"] == [] and len(_runs(db_session, sched.id)) == 2

    # attempt=2 失败（LOST）：线性退避 60s × 2 = 120s
    _fail_origin(db_session, retry.id, S.LOST, "heartbeat_lost",
                 finished_at=utc_to_cn_naive(base + timedelta(seconds=61)))
    out = schedule_engine.retry_tick(now=base + timedelta(seconds=61 + 119))
    assert out["created"] == []
    out = schedule_engine.retry_tick(now=base + timedelta(seconds=61 + 121))
    assert len(out["created"]) == 1 and out["created"][0]["attempt"] == 3
    third = db_session.get(TaskInstance, out["created"][0]["new_run_id"])
    assert third.attempt == 3

    # 第三次失败达到 max_attempts=3：不再重试
    _fail_origin(db_session, third.id, S.LOST, "server_lost",
                 finished_at=utc_to_cn_naive(base + timedelta(seconds=300)))
    out = schedule_engine.retry_tick(now=base + timedelta(seconds=3600))
    assert out["created"] == [] and len(_runs(db_session, sched.id)) == 3


def _direct_failed_run(db_session, sched, spider, status=S.FAILED, failure_class="env_error"):
    slot = cn_now().replace(microsecond=0) - timedelta(days=1, seconds=next(_SLOT_SEQ))
    run = TaskInstance(
        spider_id=spider["id"], spider_name=spider["name"], project_id=spider["project_id"],
        schedule_id=sched.id, trigger="schedule", attempt=1,
        scheduled_for=slot,
        status=status, failure_class=failure_class, finish_reason=failure_class,
        started_at=cn_now() - timedelta(minutes=10), finished_at=cn_now() - timedelta(minutes=5),
        created_at=cn_now() - timedelta(minutes=10),
    )
    db_session.add(run)
    db_session.commit()
    return run


def test_retry_conditions_and_disabled_default(db_session, coded_schedule):
    sched, spider = coded_schedule(interval_seconds=3600)
    sp = db_session.get(Spider, spider["id"])
    # 默认（无 retry_policy / max_attempts=1）不重试
    _direct_failed_run(db_session, sched, spider, S.FAILED, "exit_code")
    assert schedule_engine.retry_tick()["created"] == []

    sp.retry_policy = normalize_retry_policy({
        "max_attempts": 2, "backoff_seconds": 0, "retry_on": ["lost", "env_error"]})
    db_session.commit()
    # 普通失败（exit_code）不在条件内
    _direct_failed_run(db_session, sched, spider, S.FAILED, "exit_code")
    assert schedule_engine.retry_tick()["created"] == []
    # env_error 命中
    run3 = _direct_failed_run(db_session, sched, spider, S.FAILED, "env_error")
    out = schedule_engine.retry_tick()
    assert len(out["created"]) == 1 and out["created"][0]["run_id"] == run3.id

    # timeout 需勾选 timeout；failed 需勾选 failed；lost 默认命中
    sp.retry_policy = normalize_retry_policy({
        "max_attempts": 2, "backoff_seconds": 0, "retry_on": ["timeout"]})
    db_session.commit()
    r_to = _direct_failed_run(db_session, sched, spider, S.TIMEOUT, "timeout")
    r_fa = _direct_failed_run(db_session, sched, spider, S.FAILED, "exit_code")
    out = schedule_engine.retry_tick()
    created_ids = {c["run_id"] for c in out["created"]}
    assert r_to.id in created_ids and r_fa.id not in created_ids

    sched2, spider2 = coded_schedule(interval_seconds=3600)
    sp2 = db_session.get(Spider, spider2["id"])
    sp2.retry_policy = normalize_retry_policy({
        "max_attempts": 2, "backoff_seconds": 0, "retry_on": ["failed"]})
    db_session.commit()
    r_failed = _direct_failed_run(db_session, sched2, spider2, S.FAILED, "exit_code")
    out = schedule_engine.retry_tick()
    assert any(c["run_id"] == r_failed.id for c in out["created"])


def test_retry_unique_slot_next_fire_reached_and_disabled(db_session, coded_schedule):
    sched, spider = coded_schedule(interval_seconds=3600)
    sp = db_session.get(Spider, spider["id"])
    sp.retry_policy = normalize_retry_policy({
        "max_attempts": 5, "backoff_seconds": 0, "retry_on": ["lost"]})
    db_session.commit()
    now = utc_now().replace(microsecond=0)
    sched.next_fire_at = now + timedelta(hours=1)
    sched.next_run_time = utc_to_cn_naive(sched.next_fire_at)
    db_session.commit()

    # 唯一键防重：同槽位 attempt=2 已存在
    origin = _direct_failed_run(db_session, sched, spider, S.LOST, "heartbeat_lost")
    db_session.add(TaskInstance(
        spider_id=spider["id"], spider_name=spider["name"], schedule_id=sched.id,
        scheduled_for=origin.scheduled_for, attempt=2, trigger="retry",
        status=S.SUCCESS,
    ))
    db_session.commit()
    out = schedule_engine.retry_tick(now=now)
    assert all(c["run_id"] != origin.id for c in out["created"])

    # 下一次触发时刻已到 → 放弃并写 skipped_retry（只写一次）
    sched2, spider2 = coded_schedule(interval_seconds=3600)
    sp2 = db_session.get(Spider, spider2["id"])
    sp2.retry_policy = normalize_retry_policy({
        "max_attempts": 5, "backoff_seconds": 0, "retry_on": ["lost"]})
    sched2.next_fire_at = now - timedelta(seconds=1)
    sched2.next_run_time = utc_to_cn_naive(sched2.next_fire_at)
    db_session.commit()
    orig2 = _direct_failed_run(db_session, sched2, spider2, S.LOST, "heartbeat_lost")
    out = schedule_engine.retry_tick(now=now)
    assert out["created"] == []
    skipped = [f for f in _fires(db_session, sched2.id) if f.outcome == "skipped_retry"]
    assert len(skipped) == 1 and skipped[0].attempt == 2 and skipped[0].run_id is None
    assert "下一次触发时刻" in skipped[0].message
    schedule_engine.retry_tick(now=now)
    assert len([f for f in _fires(db_session, sched2.id) if f.outcome == "skipped_retry"]) == 1
    assert [r.id for r in _runs(db_session, sched2.id)] == [orig2.id]

    # 停用调度 → 放弃重试并写 skipped_retry
    sched3, spider3 = coded_schedule(interval_seconds=3600, enabled=False)
    sp3 = db_session.get(Spider, spider3["id"])
    sp3.retry_policy = normalize_retry_policy({
        "max_attempts": 5, "backoff_seconds": 0, "retry_on": ["lost"]})
    db_session.commit()
    _direct_failed_run(db_session, sched3, spider3, S.LOST, "heartbeat_lost")
    out = schedule_engine.retry_tick(now=now)
    assert out["created"] == []
    skipped3 = [f for f in _fires(db_session, sched3.id) if f.outcome == "skipped_retry"]
    assert len(skipped3) == 1


# ---------------------------------------------------------------------------
# 8) 多实例防重：CAS + 并发 tick / 并发 retry
# ---------------------------------------------------------------------------

def test_claim_slot_cas_only_one_wins(db_session, coded_schedule):
    sched, _ = coded_schedule()
    slot = utc_now().replace(microsecond=0)
    _set_due(db_session, sched, slot)
    db1 = SessionLocal()
    db2 = SessionLocal()
    try:
        updates = {"next_fire_at": slot + timedelta(seconds=60),
                   "next_run_time": utc_to_cn_naive(slot + timedelta(seconds=60))}
        assert schedule_engine.claim_slot(db1, sched.id, slot, updates) is True
        db1.commit()
        assert schedule_engine.claim_slot(db2, sched.id, slot, updates) is False
        db2.rollback()
    finally:
        db1.close()
        db2.close()
    db_session.expire_all()
    assert db_session.get(Schedule, sched.id).next_fire_at == slot + timedelta(seconds=60)


def test_concurrent_ticks_trigger_once(db_session, coded_schedule):
    sched, _ = coded_schedule()
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    now = utc_now()
    results = []
    barrier = threading.Barrier(2)

    def _run():
        barrier.wait()
        results.append(schedule_engine.tick(now=now))

    threads = [threading.Thread(target=_run), threading.Thread(target=_run)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    created = sum(len(r["created"]) for r in results)
    assert created == 1
    assert len(_runs(db_session, sched.id)) == 1
    created_fires = [f for f in _fires(db_session, sched.id) if f.outcome == "created"]
    assert len(created_fires) == 1


def test_concurrent_retry_ticks_create_once(db_session, coded_schedule):
    sched, spider = coded_schedule(interval_seconds=3600)
    sp = db_session.get(Spider, spider["id"])
    sp.retry_policy = normalize_retry_policy({
        "max_attempts": 3, "backoff_seconds": 0, "retry_on": ["lost"]})
    now = utc_now().replace(microsecond=0)
    sched.next_fire_at = now + timedelta(hours=1)
    sched.next_run_time = utc_to_cn_naive(sched.next_fire_at)
    db_session.commit()
    origin = _direct_failed_run(db_session, sched, spider, S.LOST, "heartbeat_lost")
    results = []
    barrier = threading.Barrier(2)

    def _run():
        barrier.wait()
        results.append(schedule_engine.retry_tick(now=now))

    threads = [threading.Thread(target=_run), threading.Thread(target=_run)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    created = sum(len(r["created"]) for r in results)
    assert created == 1
    runs = [r for r in _runs(db_session, sched.id) if r.attempt == 2]
    assert len(runs) == 1 and runs[0].retry_of_run_id == origin.id


# ---------------------------------------------------------------------------
# 3.0 前修复：占槽与触发记录（pending 标记 + 中断补记）
# ---------------------------------------------------------------------------

class _ProcessCrash(BaseException):
    """模拟进程在占槽之后、写结果之前崩溃（BaseException 不会被引擎的 except Exception 吞掉）"""


def test_create_run_exception_leaves_failed_fire(db_session, coded_schedule, monkeypatch):
    sched, _ = coded_schedule()
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)

    def boom(*a, **kw):
        raise RuntimeError("创建运行失败（模拟）")

    monkeypatch.setattr(schedule_engine, "create_scheduled_run", boom)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["failed"]) == 1
    fires = _fires(db_session, sched.id)
    assert [f.outcome for f in fires] == ["failed"]  # pending 标记原地改为 failed，没有残留
    assert "模拟" in fires[0].message
    assert _runs(db_session, sched.id) == []
    db_session.expire_all()
    assert db_session.get(Schedule, sched.id).last_run_status == "failed"


def test_crash_between_claim_and_run_is_recovered_as_failed(db_session, coded_schedule, monkeypatch):
    sched, _ = coded_schedule()
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)

    def crash(*a, **kw):
        raise _ProcessCrash()

    monkeypatch.setattr(schedule_engine, "create_scheduled_run", crash)
    with pytest.raises(_ProcessCrash):
        schedule_engine.tick(now=utc_now())
    monkeypatch.undo()

    # 槽位已消费（next_fire_at 推进），同时留下可识别的 pending 标记——不是"无痕丢失"
    db_session.expire_all()
    assert db_session.get(Schedule, sched.id).next_fire_at == slot + timedelta(seconds=60)
    fires = _fires(db_session, sched.id)
    assert [f.outcome for f in fires] == ["pending"]
    assert fires[0].scheduled_for == utc_to_cn_naive(slot)

    # 未超过阈值不补记
    assert schedule_engine.recover_pending_fires(utc_now()) == []
    # 超过阈值 → 补记 failed（tick 开头也会做）
    later = utc_now() + timedelta(seconds=settings.SCHEDULE_FIRE_PENDING_STALE_SECONDS + 5)
    rec = schedule_engine.recover_pending_fires(later)
    assert [r["outcome"] for r in rec] == ["failed"]
    fires = _fires(db_session, sched.id)
    assert fires[0].outcome == "failed" and "触发进程中断" in fires[0].message
    assert db_session.get(Schedule, sched.id).last_run_status == "failed"
    # 幂等：再次回收不重复处理
    assert schedule_engine.recover_pending_fires(later) == []


def test_crash_after_run_created_is_recovered_as_created(db_session, coded_schedule, monkeypatch):
    sched, _ = coded_schedule()
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    real = schedule_engine.create_scheduled_run

    def create_then_crash(*a, **kw):
        real(*a, **kw)
        raise _ProcessCrash()

    monkeypatch.setattr(schedule_engine, "create_scheduled_run", create_then_crash)
    with pytest.raises(_ProcessCrash):
        schedule_engine.tick(now=utc_now())
    monkeypatch.undo()
    runs = _runs(db_session, sched.id)
    assert len(runs) == 1
    assert [f.outcome for f in _fires(db_session, sched.id)] == ["pending"]

    later = utc_now() + timedelta(seconds=settings.SCHEDULE_FIRE_PENDING_STALE_SECONDS + 5)
    out = schedule_engine.tick(now=later)  # tick 开头补记
    assert [r["outcome"] for r in out["recovered"]] == ["created"]
    fire = _fires(db_session, sched.id)[0]
    assert fire.outcome == "created" and fire.run_id == runs[0].id


def test_exception_after_run_committed_counts_as_created(db_session, coded_schedule, monkeypatch):
    sched, _ = coded_schedule()
    slot = utc_now().replace(microsecond=0) - timedelta(seconds=1)
    _set_due(db_session, sched, slot)
    real = schedule_engine.create_scheduled_run

    def create_then_fail(*a, **kw):
        real(*a, **kw)
        raise RuntimeError("运行已落库后的异常（模拟）")

    monkeypatch.setattr(schedule_engine, "create_scheduled_run", create_then_fail)
    out = schedule_engine.tick(now=utc_now())
    assert len(out["created"]) == 1 and out["failed"] == []
    runs = _runs(db_session, sched.id)
    fire = _fires(db_session, sched.id)[0]
    assert fire.outcome == "created" and fire.run_id == runs[0].id


def test_pending_fire_blocks_alert_cursor_until_final(db_session, coded_schedule):
    from app.models import AlertCursor
    from app.services import alert_engine

    sched, _ = coded_schedule()
    pending = ScheduleFire(schedule_id=sched.id, scheduled_for=cn_now(), outcome="pending", attempt=1,
                           created_at=cn_now())
    db_session.add(pending)
    db_session.commit()
    alert_engine.scan_schedule_fires(db_session)
    cursor = db_session.query(AlertCursor).filter(AlertCursor.name == "schedule_fire").first()
    assert int(cursor.last_id or 0) < pending.id
    pending.outcome = "failed"
    db_session.commit()
    alert_engine.scan_schedule_fires(db_session)
    db_session.refresh(cursor)
    assert int(cursor.last_id) >= pending.id

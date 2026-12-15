"""V3 P4 告警引擎：规则类型、去重/恢复/静默/冷却、渠道发送与重试、权限与跨团队隔离。"""
import base64
import hashlib
import hmac
import json
import smtplib
import threading
import urllib.parse
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import API, auth
from app.core.time_utils import cn_now
from app.models import (
    AlertChannel, AlertOutbox, AlertRecord, AlertRule, AlertRuleChannel, AlertSeverity, EventOutbox,
    Project, Schedule, ScheduleFire, ScheduleType, Server, Spider, TaskInstance, TaskStatus,
)
from app.services import alert_engine, notification_service
from app.services.notification_service import (
    dingtalk_sign, feishu_sign, pack_channel_config, webhook_signature,
)


# ==================== 辅助 ====================

def bind(db, rule, channel):
    db.add(AlertRuleChannel(rule_id=rule.id, channel_id=channel.id, created_at=cn_now()))
    db.commit()


def make_rule(db, team_id, rule_type, **kw):
    defaults = dict(name=f"rule-{rule_type}", rule_type=rule_type, team_id=team_id,
                    scope_type="team", config=kw.pop("config", {}), cooldown_minutes=0,
                    window_minutes=60, severity="warning", enabled=True, threshold=1)
    defaults.update(kw)
    rule = AlertRule(**defaults)
    db.add(rule)
    db.commit()
    return rule


def make_run(db, spider_id, status, *, items=0, duration=None, stats=None,
             finished_at=None, started_at=None, error_message=None, team_id=None):
    spider = db.get(Spider, spider_id)
    project = db.get(Project, spider.project_id)
    now = finished_at or cn_now()
    run = TaskInstance(
        spider_id=spider_id, spider_name=spider.name, project_id=spider.project_id,
        team_id=team_id or project.team_id, status=status, items=items, items_scraped=items,
        duration=duration, stats=stats, started_at=started_at or now, finished_at=now,
        error_message=error_message, created_at=started_at or now,
    )
    db.add(run)
    db.commit()
    return run


def emit_run_event(db, run, event_status=None):
    status = event_status or run.status
    sval = status.value if hasattr(status, "value") else str(status)
    event_type = "run." + ("success" if sval == "success" else sval)
    db.add(EventOutbox(
        type=event_type,
        payload={"run_id": run.id, "to": sval, "spider_id": run.spider_id,
                 "team_id": run.team_id, "project_id": run.project_id},
        created_at=cn_now(),
    ))
    db.commit()


def consume(db, now=None):
    return alert_engine.process_pending_events(db, now=now)


def make_channel(db, channel_type="webhook", config=None, team_id=None, name="ch", enabled=True):
    packed = pack_channel_config(channel_type, config or {}, None)
    ch = AlertChannel(name=name, channel_type=channel_type, team_id=team_id,
                      config=packed, enabled=enabled)
    db.add(ch)
    db.commit()
    return ch


def firing_records(db, **filters):
    q = db.query(AlertRecord)
    for k, v in filters.items():
        q = q.filter(getattr(AlertRecord, k) == v)
    return q.order_by(AlertRecord.id).all()


class MockHTTP:
    def __init__(self):
        self.requests = []
        self.responder = lambda path, body: (200, b'{"errcode":0,"StatusCode":0,"code":0}')
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                mock.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                })
                code, resp = mock.responder(self.path, body)
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


@pytest.fixture
def mock_http():
    server = MockHTTP()
    yield server
    server.close()


# ==================== 规则类型评估 ====================

def test_run_failed_timeout_lost_and_cancel_events(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    for rt in ("run_failed", "run_timeout", "run_lost"):
        make_rule(db_session, seed["team_a"], rt)
    run_failed = make_run(db_session, spider_id, TaskStatus.FAILED, error_message="boom")
    run_timeout = make_run(db_session, spider_id, TaskStatus.TIMEOUT)
    run_lost = make_run(db_session, spider_id, TaskStatus.LOST)
    run_cancel = make_run(db_session, spider_id, TaskStatus.CANCELLED)
    for r in (run_failed, run_timeout, run_lost, run_cancel):
        emit_run_event(db_session, r)
    stats = consume(db_session)
    assert stats["processed"] == 4

    records = firing_records(db_session)
    assert sorted(r.event_type for r in records) == ["run_failed", "run_lost", "run_timeout"]
    by_type = {r.event_type: r for r in records}
    assert by_type["run_failed"].target_id == spider_id
    assert by_type["run_failed"].target_name
    assert by_type["run_failed"].status == "firing"
    assert by_type["run_failed"].fingerprint == f"{by_type['run_failed'].rule_id}:spider:{spider_id}"
    assert by_type["run_failed"].occurrence_count == 1
    assert by_type["run_failed"].rule_snapshot["rule_type"] == "run_failed"
    assert by_type["run_failed"].rule_snapshot["name"] == "rule-run_failed"


def test_event_consumed_once_idempotent(db_session, make_spider, seed):
    from app.services.run_state import complete_run
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "run_failed")
    spider = db_session.get(Spider, spider_id)
    run = TaskInstance(spider_id=spider_id, spider_name="s", project_id=spider.project_id,
                       team_id=spider.project.team_id, status=TaskStatus.RUNNING,
                       started_at=cn_now(), created_at=cn_now())
    db_session.add(run)
    db_session.commit()
    assert complete_run(run.id, TaskStatus.FAILED, error_message="x")
    outbox = db_session.query(EventOutbox).all()
    assert len(outbox) == 1 and outbox[0].type == "run.failed" and outbox[0].processed_at is None

    first = consume(db_session)
    assert first["processed"] == 1
    assert firing_records(db_session, status="firing")[0].occurrence_count == 1
    # 重复消费不会产生新记录 / 不累加
    second = consume(db_session)
    assert second["processed"] == 0
    rec = firing_records(db_session)[0]
    assert rec.occurrence_count == 1
    db_session.refresh(outbox[0])
    assert outbox[0].processed_at is not None
    # 终态不可覆盖，也不会写第二条事件
    assert complete_run(run.id, TaskStatus.FAILED) is False
    assert db_session.query(EventOutbox).count() == 1


def test_zero_items_and_success_recovery(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "zero_items", config={"threshold": 0})
    r1 = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=0)
    emit_run_event(db_session, r1)
    consume(db_session)
    rec = firing_records(db_session, status="firing")[0]
    assert rec.event_type == "zero_items"
    assert "0" in rec.message

    r2 = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=0)
    emit_run_event(db_session, r2)
    consume(db_session)
    db_session.refresh(rec)
    assert rec.occurrence_count == 2

    r3 = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=8)
    emit_run_event(db_session, r3)
    consume(db_session)
    db_session.refresh(rec)
    assert rec.status == "resolved" and rec.resolved_at is not None and rec.resolved_by is None
    assert firing_records(db_session, status="firing") == []


def test_items_drop_uses_median_of_recent_successes(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    base = cn_now() - timedelta(hours=2)
    for i, val in enumerate((100, 110, 90)):
        make_run(db_session, spider_id, TaskStatus.SUCCESS, items=val,
                 finished_at=base + timedelta(minutes=i), started_at=base + timedelta(minutes=i))
    make_rule(db_session, seed["team_a"], "items_drop",
              config={"window": 3, "percent": 50, "min_samples": 2})
    r = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=40)
    emit_run_event(db_session, r)
    consume(db_session)
    rec = firing_records(db_session)[0]
    assert rec.event_type == "items_drop"
    assert "中位数" in rec.message and "100" in rec.message

    r2 = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=80, finished_at=cn_now() + timedelta(minutes=1))
    emit_run_event(db_session, r2)
    consume(db_session)
    db_session.refresh(rec)
    assert rec.status == "resolved"


def test_items_drop_does_not_fire_without_enough_history(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "items_drop",
              config={"window": 5, "percent": 50, "min_samples": 3})
    make_run(db_session, spider_id, TaskStatus.SUCCESS, items=100)
    r = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=1)
    emit_run_event(db_session, r)
    consume(db_session)
    assert firing_records(db_session) == []


def test_error_rate_from_status_codes_and_recovery(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "error_rate", config={"threshold_percent": 5})
    r1 = make_run(db_session, spider_id, TaskStatus.SUCCESS,
                  stats={"status_codes": {"200": 90, "502": 10}})
    emit_run_event(db_session, r1)
    consume(db_session)
    rec = firing_records(db_session)[0]
    assert rec.event_type == "error_rate" and "10.0%" in rec.message

    r2 = make_run(db_session, spider_id, TaskStatus.SUCCESS,
                  stats={"status_codes": {"200": 100}})
    emit_run_event(db_session, r2)
    consume(db_session)
    db_session.refresh(rec)
    assert rec.status == "resolved"


def test_error_rate_from_errors_and_requests(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "error_rate", config={"threshold_percent": 20})
    r = make_run(db_session, spider_id, TaskStatus.SUCCESS,
                 stats={"requests": 50, "errors": 15})
    emit_run_event(db_session, r)
    consume(db_session)
    assert firing_records(db_session)[0].event_type == "error_rate"


def test_duration_anomaly_fixed_and_median(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    base = cn_now() - timedelta(hours=3)
    for i, d in enumerate((10, 12, 11)):
        make_run(db_session, spider_id, TaskStatus.SUCCESS, duration=d,
                 finished_at=base + timedelta(minutes=i), started_at=base + timedelta(minutes=i))
    make_rule(db_session, seed["team_a"], "duration_anomaly",
              config={"multiplier": 3, "window": 5, "min_samples": 3})
    slow = make_run(db_session, spider_id, TaskStatus.SUCCESS, duration=100)
    emit_run_event(db_session, slow)
    consume(db_session)
    rec = firing_records(db_session)[0]
    assert rec.event_type == "duration_anomaly" and "倍" in rec.message

    fast = make_run(db_session, spider_id, TaskStatus.SUCCESS, duration=10, finished_at=cn_now() + timedelta(minutes=1))
    emit_run_event(db_session, fast)
    consume(db_session)
    db_session.refresh(rec)
    assert rec.status == "resolved"

    # 固定秒数阈值
    rule_fixed = make_rule(db_session, seed["team_a"], "duration_anomaly",
                           config={"max_seconds": 30}, name="fixed")
    slow2 = make_run(db_session, spider_id, TaskStatus.SUCCESS, duration=60,
                     finished_at=cn_now() + timedelta(minutes=2))
    emit_run_event(db_session, slow2)
    consume(db_session)
    fixed_recs = [r for r in firing_records(db_session) if r.rule_id == rule_fixed.id]
    assert len(fixed_recs) == 1 and "固定阈值" in fixed_recs[0].message


def test_consecutive_failures_and_success_recovery(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "consecutive_failures", threshold=2, config={"count": 2})
    for _ in range(2):
        r = make_run(db_session, spider_id, TaskStatus.FAILED)
        emit_run_event(db_session, r)
        consume(db_session)
    rec = firing_records(db_session)[0]
    assert rec.event_type == "consecutive_failures" and "2 次" in rec.message
    ok = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=5)
    emit_run_event(db_session, ok)
    consume(db_session)
    db_session.refresh(rec)
    assert rec.status == "resolved"


def test_stale_spider_scan_and_recovery(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    old = cn_now() - timedelta(hours=30)
    make_run(db_session, spider_id, TaskStatus.SUCCESS, items=1, finished_at=old, started_at=old - timedelta(minutes=5))
    make_rule(db_session, seed["team_a"], "stale_spider", config={"hours": 24})
    alert_engine.scan_stale_spiders(db_session)
    records = firing_records(db_session)
    assert len(records) == 1 and records[0].event_type == "stale_spider"
    assert records[0].target_id == spider_id

    # 成功运行后扫描恢复
    make_run(db_session, spider_id, TaskStatus.SUCCESS, items=1, finished_at=cn_now(), started_at=cn_now() - timedelta(minutes=1))
    alert_engine.scan_stale_spiders(db_session)
    db_session.refresh(records[0])
    assert records[0].status == "resolved"


def test_schedule_missed_scan_cursor_and_recovery(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    spider = db_session.get(Spider, spider_id)
    sched = Schedule(project_id=spider.project_id, team_id=spider.project.team_id, spider_id=spider_id,
                     spider_name=spider.name, schedule_type=ScheduleType.INTERVAL, interval_seconds=60,
                     enabled=True, created_by=seed["admin"])
    db_session.add(sched)
    db_session.commit()
    make_rule(db_session, seed["team_a"], "schedule_missed")
    db_session.add(ScheduleFire(schedule_id=sched.id, outcome="skipped_overlap", message="并发守卫",
                                created_at=cn_now()))
    db_session.commit()
    alert_engine.scan_schedule_fires(db_session)
    rec = firing_records(db_session)[0]
    assert rec.event_type == "schedule_missed" and rec.target_id == sched.id
    assert "skipped_overlap" in rec.message
    # 游标不重复消费
    alert_engine.scan_schedule_fires(db_session)
    assert firing_records(db_session)[0].occurrence_count == 1

    db_session.add(ScheduleFire(schedule_id=sched.id, outcome="failed", message="boom", created_at=cn_now()))
    db_session.commit()
    alert_engine.scan_schedule_fires(db_session)
    db_session.refresh(rec)
    assert rec.occurrence_count == 2 and refetch_status(db_session, rec.id) == "firing"

    db_session.add(ScheduleFire(schedule_id=sched.id, outcome="created", run_id=None, created_at=cn_now()))
    db_session.commit()
    alert_engine.scan_schedule_fires(db_session)
    assert firing_records(db_session, status="resolved")[0].id == rec.id


def refetch_status(db, record_id):
    db.expire_all()
    return db.get(AlertRecord, record_id).status


def test_node_offline_duration_label_scope_and_maintenance(db_session, seed):
    now = cn_now()
    server = Server(name="srv-a", host="10.0.0.1", team_id=seed["team_a"], labels={"env": "prod"},
                    agent_state="offline", admin_state="active",
                    last_heartbeat_at=now - timedelta(minutes=10))
    maint = Server(name="srv-m", host="10.0.0.2", team_id=seed["team_a"], labels={"env": "prod"},
                   agent_state="offline", admin_state="maintenance",
                   last_heartbeat_at=now - timedelta(minutes=10))
    db_session.add_all([server, maint])
    db_session.commit()
    make_rule(db_session, seed["team_a"], "node_offline", scope_type="server_label",
              scope_ref={"env": "prod"}, config={"minutes": 5})
    # 事件触发（已离线 10 分钟 ≥ 5）
    db_session.add(EventOutbox(type="server.offline",
                               payload={"server_id": server.id, "name": server.name}, created_at=now))
    db_session.add(EventOutbox(type="server.offline",
                               payload={"server_id": maint.id, "name": maint.name}, created_at=now))
    db_session.commit()
    consume(db_session, now=now)
    records = firing_records(db_session)
    assert len(records) == 1 and records[0].target_id == server.id
    assert records[0].event_type == "node_offline" and records[0].severity == "critical"
    # 维护中的服务器不出告警
    assert not [r for r in db_session.query(AlertRecord).all() if r.target_id == maint.id]

    # 扫描恢复：在线
    server.agent_state = "online"
    db_session.commit()
    alert_engine.scan_offline_servers(db_session, now=now + timedelta(minutes=1))
    db_session.refresh(records[0])
    assert records[0].status == "resolved"

    # 扫描触发（离线未达阈值不触发，达到后触发）
    srv2 = Server(name="srv-b", host="10.0.0.3", team_id=seed["team_a"], labels={"env": "prod"},
                  agent_state="offline", admin_state="active",
                  last_heartbeat_at=now - timedelta(minutes=1))
    db_session.add(srv2)
    db_session.commit()
    alert_engine.scan_offline_servers(db_session, now=now)
    assert [r for r in firing_records(db_session) if r.target_id == srv2.id] == []
    alert_engine.scan_offline_servers(db_session, now=now + timedelta(minutes=6))
    assert len([r for r in firing_records(db_session) if r.target_id == srv2.id]) == 1


def test_queue_backlog_dead_letter_and_runtime_alert(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "queue_backlog", config={"threshold": 100})
    make_rule(db_session, seed["team_a"], "dead_letter", config={"threshold": 1})
    make_rule(db_session, seed["team_a"], "runtime_alert", name="runtime")
    r = make_run(db_session, spider_id, TaskStatus.SUCCESS, items=1,
                 stats={"queue_backlog": 150, "dead_letter": 3})
    emit_run_event(db_session, r)
    db_session.add(EventOutbox(type="runtime.alert", payload={
        "spider_id": spider_id, "team_id": seed["team_a"], "message": "运行时队列异常",
        "severity": "warning", "object_type": "spider", "object_id": spider_id,
    }, created_at=cn_now()))
    db_session.commit()
    consume(db_session)
    by_type = {rec.event_type: rec for rec in firing_records(db_session)}
    assert {"queue_backlog", "dead_letter", "runtime_alert"} <= set(by_type)
    assert "运行时队列异常" in by_type["runtime_alert"].message


# ==================== 去重 / 冷却 / 静默 / 恢复通知 ====================

def test_cooldown_accumulates_counts_and_expires(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    rule = make_rule(db_session, seed["team_a"], "run_failed", cooldown_minutes=30)
    t0 = cn_now()
    r1 = make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=t0)
    emit_run_event(db_session, r1)
    consume(db_session, now=t0)
    rec = firing_records(db_session)[0]
    assert rec.occurrence_count == 1

    # 恢复
    ok = make_run(db_session, spider_id, TaskStatus.SUCCESS, finished_at=t0 + timedelta(minutes=1))
    emit_run_event(db_session, ok)
    consume(db_session, now=t0 + timedelta(minutes=1))
    db_session.refresh(rec)
    assert rec.status == "resolved" and rec.occurrence_count == 1

    # 冷却期内再次失败：只累加计数、不新建记录
    r2 = make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=t0 + timedelta(minutes=5))
    emit_run_event(db_session, r2)
    consume(db_session, now=t0 + timedelta(minutes=5))
    db_session.refresh(rec)
    assert len(firing_records(db_session)) == 1
    assert rec.status == "resolved" and rec.occurrence_count == 2

    # 冷却期过后再次失败：新建记录
    r3 = make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=t0 + timedelta(minutes=40))
    emit_run_event(db_session, r3)
    consume(db_session, now=t0 + timedelta(minutes=40))
    all_recs = firing_records(db_session)
    assert len(all_recs) == 2
    assert all_recs[1].status == "firing" and all_recs[1].rule_id == rule.id


def test_rule_silence_suppresses_new_record_and_notification(db_session, make_spider, seed, mock_http):
    spider_id = make_spider()["id"]
    ch = make_channel(db_session, "dingtalk", {"webhook_url": f"{mock_http.url}/hook", "secret": "s"},
                      team_id=seed["team_a"])
    rule = make_rule(db_session, seed["team_a"], "run_failed")
    bind(db_session, rule, ch)
    now = cn_now()
    rule.silent_until = now + timedelta(minutes=10)
    db_session.commit()
    r1 = make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=now)
    emit_run_event(db_session, r1)
    consume(db_session, now=now)
    assert firing_records(db_session) == []
    assert db_session.query(AlertOutbox).count() == 0

    # 解除静默后正常触发并入队
    rule.silent_until = None
    db_session.commit()
    r2 = make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=now + timedelta(minutes=1))
    emit_run_event(db_session, r2)
    consume(db_session, now=now + timedelta(minutes=1))
    assert len(firing_records(db_session)) == 1
    outbox = db_session.query(AlertOutbox).all()
    assert len(outbox) == 1 and outbox[0].payload["event"] == "firing"


def test_notify_on_resolve_enqueues_recovery_notification(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    ch = make_channel(db_session, "wecom", {"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x"},
                      team_id=seed["team_a"])
    rule = make_rule(db_session, seed["team_a"], "run_failed", notify_on_resolve=True)
    bind(db_session, rule, ch)
    now = cn_now()
    r1 = make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=now)
    emit_run_event(db_session, r1)
    consume(db_session, now=now)
    rec = firing_records(db_session)[0]
    r2 = make_run(db_session, spider_id, TaskStatus.SUCCESS, finished_at=now + timedelta(minutes=1))
    emit_run_event(db_session, r2)
    consume(db_session, now=now + timedelta(minutes=1))
    db_session.refresh(rec)
    assert rec.status == "resolved"
    outboxes = db_session.query(AlertOutbox).order_by(AlertOutbox.id).all()
    assert [o.payload["event"] for o in outboxes] == ["firing", "resolved"]
    resolved_payload = outboxes[1].payload
    assert resolved_payload["status"] == "resolved"
    assert resolved_payload["resolved_at"]


def test_notify_on_resolve_false_does_not_enqueue_resolved(db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    ch = make_channel(db_session, "wecom", {"webhook_url": "https://qyapi.weixin.qq.com/x?key=x"},
                      team_id=seed["team_a"])
    rule = make_rule(db_session, seed["team_a"], "run_failed", notify_on_resolve=False)
    bind(db_session, rule, ch)
    now = cn_now()
    emit_run_event(db_session, make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=now))
    consume(db_session, now=now)
    emit_run_event(db_session, make_run(db_session, spider_id, TaskStatus.SUCCESS,
                                        finished_at=now + timedelta(minutes=1)))
    consume(db_session, now=now + timedelta(minutes=1))
    assert [o.payload["event"] for o in db_session.query(AlertOutbox).all()] == ["firing"]


# ==================== 渠道发送格式 / 重试 ====================

def test_dingtalk_feishu_wecom_webhook_payloads_and_signatures(db_session, make_spider, seed, mock_http):
    spider_id = make_spider()["id"]
    now = cn_now()
    # 每个渠道各建一条规则并绑定，触发同一次 run_failed 事件
    chs = {
        "dingtalk": make_channel(db_session, "dingtalk", {
            "webhook_url": f"{mock_http.url}/dingtalk?access_token=abc", "secret": "SEC_DD"}, seed["team_a"], "dd"),
        "feishu": make_channel(db_session, "feishu", {
            "webhook_url": f"{mock_http.url}/feishu/hook", "secret": "SEC_FS"}, seed["team_a"], "fs"),
        "wecom": make_channel(db_session, "wecom", {
            "webhook_url": f"{mock_http.url}/wecom?key=xyz"}, seed["team_a"], "wc"),
        "webhook": make_channel(db_session, "webhook", {
            "url": f"{mock_http.url}/custom", "secret": "SEC_HOOK"}, seed["team_a"], "wh"),
    }
    for ct, ch in chs.items():
        rule = make_rule(db_session, seed["team_a"], "run_failed", name=f"r-{ct}")
        bind(db_session, rule, ch)
    run = make_run(db_session, spider_id, TaskStatus.FAILED, error_message="boom", finished_at=now)
    emit_run_event(db_session, run)
    consume(db_session, now=now)
    result = alert_engine.process_alert_outbox(db_session, now=now)
    assert result["sent"] == 4 and result["failed"] == 0
    reqs = {r["path"].split("?")[0]: r for r in mock_http.requests}
    assert set(reqs) == {"/dingtalk", "/feishu/hook", "/wecom", "/custom"}

    # 钉钉：加签 timestamp + sign（URL 查询串）与 markdown 请求体
    dd = reqs["/dingtalk"]
    parsed = urllib.parse.urlsplit(dd["path"])
    qs = urllib.parse.parse_qs(parsed.query)
    assert qs["access_token"] == ["abc"] and len(qs["timestamp"]) == 1 and len(qs["sign"]) == 1
    ts = qs["timestamp"][0]
    expected_sign = base64.b64encode(hmac.new(b"SEC_DD", f"{ts}\nSEC_DD".encode(), hashlib.sha256).digest()).decode()
    assert qs["sign"][0] == expected_sign
    assert dingtalk_sign("SEC_DD", ts)  # 函数可用
    dd_body = json.loads(dd["body"])
    assert dd_body["msgtype"] == "markdown"
    assert "r-dingtalk" in dd_body["markdown"]["title"]
    assert "boom" in dd_body["markdown"]["text"]

    # 飞书：timestamp + sign 在 body 中，text 消息
    fs = reqs["/feishu/hook"]
    fs_body = json.loads(fs["body"])
    assert fs_body["msg_type"] == "text" and "r-feishu" in fs_body["content"]["text"]
    assert fs_body["sign"] == feishu_sign("SEC_FS", fs_body["timestamp"])
    expected_fs = base64.b64encode(hmac.new(f"{fs_body['timestamp']}\nSEC_FS".encode(), b"", hashlib.sha256).digest()).decode()
    assert fs_body["sign"] == expected_fs

    # 企微：markdown
    wc_body = json.loads(reqs["/wecom"]["body"])
    assert wc_body["msgtype"] == "markdown" and "r-wecom" in wc_body["markdown"]["content"]

    # 通用 webhook：record 摘要 + HMAC 签名头
    wh = reqs["/custom"]
    assert wh["headers"]["x-crawlopilot-signature"].startswith("sha256=")
    assert wh["headers"]["x-crawlopilot-signature"] == "sha256=" + webhook_signature(wh["body"], "SEC_HOOK")
    wh_body = json.loads(wh["body"])
    assert wh_body["event"] == "alert.firing"
    assert wh_body["record"]["rule_name"] == "r-webhook"
    assert wh_body["record"]["message"] and "boom" in wh_body["record"]["message"]
    assert wh_body["record"]["status"] == "firing"


def test_email_channel_starttls_and_ssl(db_session, seed, monkeypatch):
    instances = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host, self.port, self.calls = host, port, []
            self.ehlo_calls = 0
            instances.append(self)

        def ehlo(self):
            self.ehlo_calls += 1
            self.calls.append("ehlo")

        def starttls(self):
            self.calls.append("starttls")

        def login(self, u, p):
            self.calls.append(("login", u, p))

        def sendmail(self, frm, to, msg):
            self.calls.append(("sendmail", frm, to, msg))

        def quit(self):
            self.calls.append("quit")

        def close(self):
            pass

    class FakeSMTPSSL(FakeSMTP):
        pass

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)

    payload = {"event": "firing", "rule_name": "邮件规则", "rule_type": "run_failed", "severity": "critical",
               "status": "firing", "target_name": "spider-x", "message": "失败原因", "occurred_at": cn_now()}
    tls_ch = make_channel(db_session, "email", {
        "host": "smtp.local", "port": 587, "username": "u@x", "password": "pw-secret",
        "from_addr": "from@x", "to_addrs": ["a@x", "b@x"], "use_starttls": True,
    }, team_id=seed["team_a"], name="mail-tls")
    notification_service.send_channel_payload(tls_ch, payload)
    assert len(instances) == 1
    s = instances[0]
    assert (s.host, s.port) == ("smtp.local", 587)
    assert "starttls" in s.calls
    assert ("login", "u@x", "pw-secret") in s.calls
    send_call = [c for c in s.calls if isinstance(c, tuple) and c[0] == "sendmail"][0]
    assert send_call[1] == "from@x" and send_call[2] == ["a@x", "b@x"]
    from email import message_from_string
    from email.header import decode_header, make_header
    mail = message_from_string(send_call[3])
    subject = str(make_header(decode_header(mail["Subject"])))
    body_text = mail.get_payload(decode=True).decode("utf-8")
    assert "邮件规则" in subject and "失败原因" in body_text
    assert mail["From"] == "from@x" and "a@x" in mail["To"] and "b@x" in mail["To"]
    assert "quit" in s.calls

    ssl_ch = make_channel(db_session, "email", {
        "host": "smtp.local", "port": 465, "username": "u@x", "password": "pw2",
        "from_addr": "from@x", "to": "c@x", "use_ssl": True,
    }, team_id=seed["team_a"], name="mail-ssl")
    notification_service.send_channel_payload(ssl_ch, payload)
    ssl_inst = instances[-1]
    assert isinstance(ssl_inst, FakeSMTPSSL) and ssl_inst.port == 465
    assert "starttls" not in ssl_inst.calls


def test_alert_outbox_retry_backoff_and_max_attempts(db_session, make_spider, seed, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "ALERT_OUTBOX_RETRY_BASE_SECONDS", 60)
    monkeypatch.setattr(settings, "ALERT_OUTBOX_RETRY_MAX_SECONDS", 300)
    monkeypatch.setattr(settings, "ALERT_OUTBOX_MAX_ATTEMPTS", 3)
    spider_id = make_spider()["id"]
    ch = make_channel(db_session, "webhook", {"url": "http://127.0.0.1:9/hook"}, team_id=seed["team_a"])
    rule = make_rule(db_session, seed["team_a"], "run_failed")
    bind(db_session, rule, ch)
    t0 = cn_now()
    emit_run_event(db_session, make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=t0))
    consume(db_session, now=t0)
    assert db_session.query(AlertOutbox).count() == 1

    calls = []

    def flaky_sender(channel, payload):
        calls.append(payload["event"])
        if len(calls) <= 2:
            raise RuntimeError(f"send failed #{len(calls)}")

    stats = alert_engine.process_alert_outbox(db_session, now=t0, sender=flaky_sender)
    assert stats["retried"] == 1 and stats["sent"] == 0
    row = db_session.query(AlertOutbox).one()
    assert row.status == "pending" and row.attempts == 1 and "send failed #1" in row.last_error
    assert row.next_attempt_at == t0 + timedelta(seconds=60)

    # 未到下次尝试时间：跳过
    stats = alert_engine.process_alert_outbox(db_session, now=t0 + timedelta(seconds=30), sender=flaky_sender)
    assert stats == {"sent": 0, "retried": 0, "failed": 0} and len(calls) == 1

    stats = alert_engine.process_alert_outbox(db_session, now=t0 + timedelta(seconds=60), sender=flaky_sender)
    assert stats["retried"] == 1
    db_session.refresh(row)
    assert row.attempts == 2 and row.next_attempt_at == t0 + timedelta(seconds=60 + 120)

    stats = alert_engine.process_alert_outbox(db_session, now=t0 + timedelta(seconds=180), sender=flaky_sender)
    assert stats["sent"] == 1
    db_session.refresh(row)
    assert row.status == "sent" and row.attempts == 3 and row.sent_at is not None and row.last_error is None
    assert len(calls) == 3

    # 超过最大尝试次数 → failed
    ch2 = make_channel(db_session, "webhook", {"url": "http://127.0.0.1:9/hook2"}, team_id=seed["team_a"], name="ch2")
    rule2 = make_rule(db_session, seed["team_a"], "run_timeout", name="r2")
    bind(db_session, rule2, ch2)
    emit_run_event(db_session, make_run(db_session, spider_id, TaskStatus.TIMEOUT, finished_at=t0))
    consume(db_session, now=t0)
    # 新触发产生 firing 之外还有 run_timeout 的 outbox；先清理上一条已发送，只留新规则 outbox 待发
    pending = db_session.query(AlertOutbox).filter(AlertOutbox.status == "pending").all()
    assert len(pending) == 1

    def always_fail(channel, payload):
        raise RuntimeError("nope")

    for offset in (0, 60, 180):
        alert_engine.process_alert_outbox(db_session, now=t0 + timedelta(seconds=offset), sender=always_fail)
    db_session.refresh(pending[0])
    assert pending[0].status == "failed" and pending[0].attempts == 3
    assert "nope" in pending[0].last_error


# ==================== API / 权限 / 跨团队 / 脱敏 / 测试发送 ====================

def test_rule_api_crud_silence_filters_and_channels(client, db_session, admin_token, user_token, seed):
    h = auth(user_token)
    # 创建团队渠道（alice 团队 A maintainer）
    ch_resp = client.post(f"{API}/alerts/channels", json={
        "name": "团队钉钉", "channel_type": "dingtalk", "team_id": seed["team_a"],
        "config": {"webhook_url": "https://oapi.dingtalk.com/robot/send?access_token=TOKEN123",
                   "secret": "SEC_ABC"},
    }, headers=h)
    assert ch_resp.status_code == 201, ch_resp.text
    ch = ch_resp.json()
    assert ch["team_id"] == seed["team_a"]
    assert ch["config"]["webhook_url"] == "https://oapi.dingtalk.com/***"
    assert ch["has_secret"] is True
    assert "TOKEN123" not in json.dumps(ch) and "SEC_ABC" not in json.dumps(ch)
    assert "gAAAA" not in json.dumps(ch)
    # 落库密文
    db_ch = db_session.get(AlertChannel, ch["id"])
    assert str(db_ch.config["webhook_url"]).startswith("gAAAA")
    assert notification_service.decrypt_channel_config(db_ch)["secret"] == "SEC_ABC"

    # 创建规则（绑定渠道）
    rule_resp = client.post(f"{API}/alerts/rules", json={
        "name": "失败告警", "rule_type": "run_failed", "team_id": seed["team_a"],
        "scope_type": "team", "config": {}, "severity": "critical",
        "cooldown_minutes": 15, "channel_ids": [ch["id"]], "notify_on_resolve": True,
    }, headers=h)
    assert rule_resp.status_code == 201, rule_resp.text
    rule = rule_resp.json()
    assert rule["rule_type"] == "run_failed" and rule["team_id"] == seed["team_a"]
    assert rule["channel_ids"] == [ch["id"]]
    assert [c["name"] for c in rule["channels"]] == ["团队钉钉"]

    # 列表分页与筛选
    client.post(f"{API}/alerts/rules", json={"name": "零条", "rule_type": "zero_items",
                                            "team_id": seed["team_a"], "scope_type": "team"}, headers=h)
    lst = client.get(f"{API}/alerts/rules", params={"team_id": seed["team_a"], "limit": 1}, headers=h)
    assert lst.status_code == 200
    data = lst.json()
    assert data["total"] == 2 and len(data["items"]) == 1
    flt = client.get(f"{API}/alerts/rules", params={"rule_type": "zero_items"}, headers=h).json()
    assert flt["total"] == 1 and flt["items"][0]["name"] == "零条"
    assert flt["items"][0]["config"]["threshold"] == 0

    # 更新（改名 / 启用 / 配置合并）
    upd = client.patch(f"{API}/alerts/rules/{rule['id']}", json={"name": "新名字", "enabled": False,
                                                                 "config": {"limit": 3}}, headers=h)
    assert upd.status_code == 200, upd.text
    assert upd.json()["name"] == "新名字" and upd.json()["enabled"] is False
    assert upd.json()["channel_ids"] == [ch["id"]]

    # 静默 minutes
    sil = client.post(f"{API}/alerts/rules/{rule['id']}/silence", json={"minutes": 30}, headers=h)
    assert sil.status_code == 200 and sil.json()["is_silenced"] is True
    assert sil.json()["silent_remaining_seconds"] > 0
    # 解除静默
    unsil = client.post(f"{API}/alerts/rules/{rule['id']}/unsilence", headers=h)
    assert unsil.status_code == 200 and unsil.json()["is_silenced"] is False
    # 静默 until 与非法参数
    future = (cn_now() + timedelta(hours=1)).isoformat()
    sil2 = client.post(f"{API}/alerts/rules/{rule['id']}/silence", json={"until": future}, headers=h)
    assert sil2.status_code == 200 and sil2.json()["is_silenced"] is True
    bad = client.post(f"{API}/alerts/rules/{rule['id']}/silence", json={"minutes": 0}, headers=h)
    assert bad.status_code == 400
    # 删除
    dele = client.delete(f"{API}/alerts/rules/{rule['id']}", headers=h)
    assert dele.status_code == 200
    assert db_session.query(AlertRuleChannel).filter(AlertRuleChannel.rule_id == rule["id"]).count() == 0


def test_channel_update_keeps_secrets_masked_and_audit(client, db_session, user_token, seed):
    h = auth(user_token)
    resp = client.post(f"{API}/alerts/channels", json={
        "name": "mail", "channel_type": "email", "team_id": seed["team_a"],
        "config": {"host": "smtp.local", "port": 587, "username": "u",
                   "password": "smtp-secret", "from_addr": "from@x", "to_addrs": ["to@x"],
                   "use_starttls": True},
    }, headers=h)
    assert resp.status_code == 201, resp.text
    ch = resp.json()
    assert ch["channel_type"] == "email" and ch["has_password"] is True
    assert "smtp-secret" not in json.dumps(ch) and "password" not in ch["config"]
    assert ch["config"]["host"] == "smtp.local" and ch["config"]["to_addrs"] == ["to@x"]

    # 只改名称：密码保留
    upd = client.patch(f"{API}/alerts/channels/{ch['id']}", json={"name": "mail2"}, headers=h)
    assert upd.status_code == 200 and upd.json()["has_password"] is True
    db_ch = db_session.get(AlertChannel, ch["id"])
    assert notification_service.decrypt_channel_config(db_ch)["password"] == "smtp-secret"
    # 更新密码为新值
    upd2 = client.patch(f"{API}/alerts/channels/{ch['id']}", json={
        "config": {"password": "new-secret"}}, headers=h)
    assert upd2.status_code == 200
    db_session.refresh(db_ch)
    assert notification_service.decrypt_channel_config(db_ch)["password"] == "new-secret"
    assert notification_service.decrypt_channel_config(db_ch)["host"] == "smtp.local"
    # 旧 webhook_url 兼容创建
    legacy = client.post(f"{API}/alerts/channels", json={
        "name": "legacy", "channel_type": "dingtalk", "team_id": seed["team_a"],
        "webhook_url": "https://oapi.dingtalk.com/robot/send?access_token=OLD",
    }, headers=h)
    assert legacy.status_code == 201
    assert legacy.json()["config"]["webhook_url"] == "https://oapi.dingtalk.com/***"
    assert legacy.json()["has_secret"] is False
    # 审计记录
    from app.models import AuditLog
    db_session.expire_all()
    rows = db_session.query(AuditLog).filter(AuditLog.action.like("alert.channel.%")).all()
    assert any(r.action == "alert.channel.create" for r in rows)
    assert "smtp-secret" not in str([r.changes for r in rows])


def test_channel_test_endpoint_success_and_failure(client, user_token, seed, mock_http, monkeypatch):
    h = auth(user_token)
    resp = client.post(f"{API}/alerts/channels", json={
        "name": "测试钉钉", "channel_type": "dingtalk", "team_id": seed["team_a"],
        "config": {"webhook_url": f"{mock_http.url}/ok", "secret": "T"},
    }, headers=h)
    assert resp.status_code == 201, resp.text
    cid = resp.json()["id"]
    out = client.post(f"{API}/alerts/channels/{cid}/test", headers=h)
    assert out.status_code == 200 and out.json()["success"] is True
    assert len(mock_http.requests) == 1
    body = json.loads(mock_http.requests[0]["body"])
    assert body["msgtype"] == "markdown" and "测试通知" in body["markdown"]["title"]

    # 失败详情
    mock_http.responder = lambda path, body: (500, b'{"errcode":1,"errmsg":"bad"}')
    fail = client.post(f"{API}/alerts/channels/{cid}/test", headers=h)
    assert fail.status_code == 200
    assert fail.json()["success"] is False and fail.json()["detail"]


def test_permissions_cross_team_isolation(client, db_session, admin_token, user_token, user2_token,
                                          make_member, seed):
    from app.core.permissions import TeamRole
    ha, hb, hadm = auth(user_token), auth(user2_token), auth(admin_token)

    # alice（团队 A）建规则
    r = client.post(f"{API}/alerts/rules", json={
        "name": "A规则", "rule_type": "run_failed", "team_id": seed["team_a"], "scope_type": "team",
    }, headers=ha)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]

    # bob（团队 B）看不到、改不了、删不了、静默不了
    assert client.get(f"{API}/alerts/rules", headers=hb).json()["total"] == 0
    assert client.patch(f"{API}/alerts/rules/{rid}", json={"name": "x"}, headers=hb).status_code == 404
    assert client.delete(f"{API}/alerts/rules/{rid}", headers=hb).status_code == 404
    assert client.post(f"{API}/alerts/rules/{rid}/silence", json={"minutes": 5}, headers=hb).status_code == 404
    # bob 不能以团队 A 建规则 / 查渠道
    assert client.post(f"{API}/alerts/rules", json={
        "name": "越权", "rule_type": "run_failed", "team_id": seed["team_a"], "scope_type": "team",
    }, headers=hb).status_code == 404
    assert client.get(f"{API}/alerts/channels", params={"team_id": seed["team_a"]}, headers=hb).status_code == 404

    # 团队 A 记录
    from app.models import AlertRecord
    rec = AlertRecord(rule_id=rid, event_type="run_failed", target_id=None, target_name="s",
                      team_id=seed["team_a"], message="err", severity=AlertSeverity.WARNING, status="firing",
                      fingerprint=f"{rid}:spider:1", occurrence_count=1, created_at=cn_now(),
                      first_seen_at=cn_now(), last_seen_at=cn_now())
    db_session.add(rec)
    db_session.commit()
    assert client.get(f"{API}/alerts/records", headers=hb).json()["total"] == 0
    assert client.get(f"{API}/alerts/records", params={"team_id": seed["team_a"]}, headers=hb).status_code == 404
    assert client.post(f"{API}/alerts/records/{rec.id}/ack", headers=hb).status_code == 404
    assert client.post(f"{API}/alerts/records/{rec.id}/resolve", headers=hb).status_code == 404
    assert client.post(f"{API}/alerts/records/batch-ack", json={"ids": [rec.id]}, headers=hb).status_code == 404
    # alice 可确认
    ack = client.post(f"{API}/alerts/records/{rec.id}/ack", headers=ha)
    assert ack.status_code == 200 and ack.json()["acknowledged"] is True

    # viewer 可读不可写
    vid, vtoken = make_member(seed["team_a"], TeamRole.VIEWER)
    hv = auth(vtoken)
    assert client.get(f"{API}/alerts/rules", headers=hv).status_code == 200
    assert client.post(f"{API}/alerts/rules", json={
        "name": "v", "rule_type": "run_failed", "team_id": seed["team_a"], "scope_type": "team",
    }, headers=hv).status_code == 403
    assert client.patch(f"{API}/alerts/rules/{rid}", json={"name": "v"}, headers=hv).status_code == 403
    assert client.post(f"{API}/alerts/records/{rec.id}/ack", headers=hv).status_code == 403

    # 平台级渠道仅管理员；团队成员看不到 / 改不了
    pch = client.post(f"{API}/alerts/channels", json={
        "name": "平台渠道", "channel_type": "webhook", "config": {"url": "https://hooks.example.com/x"},
    }, headers=hadm)
    assert pch.status_code == 201 and pch.json()["team_id"] is None
    pch_id = pch.json()["id"]
    assert all(c["id"] != pch_id for c in client.get(f"{API}/alerts/channels", headers=ha).json())
    assert client.patch(f"{API}/alerts/channels/{pch_id}", json={"name": "x"}, headers=ha).status_code == 404
    assert client.post(f"{API}/alerts/channels", json={
        "name": "越权平台", "channel_type": "webhook", "config": {"url": "https://x/y"},
    }, headers=ha).status_code == 403
    # 团队规则不能绑定其它团队渠道
    bch = client.post(f"{API}/alerts/channels", json={
        "name": "B渠道", "channel_type": "webhook", "team_id": seed["team_b"],
        "config": {"url": "https://b.example.com/x"},
    }, headers=hb)
    assert bch.status_code == 201
    bad_bind = client.patch(f"{API}/alerts/rules/{rid}", json={"channel_ids": [bch.json()["id"]]}, headers=ha)
    assert bad_bind.status_code == 404
    bad_bind2 = client.post(f"{API}/alerts/rules", json={
        "name": "绑定他人渠道", "rule_type": "run_failed", "team_id": seed["team_a"],
        "scope_type": "team", "channel_ids": [bch.json()["id"]],
    }, headers=ha)
    assert bad_bind2.status_code == 404


def test_records_api_filters_batch_ack_resolve(client, db_session, user_token, seed):
    h = auth(user_token)
    # 通过引擎造两条记录（不同规则 / 状态）
    from app.models import AlertRule
    r1 = AlertRule(name="r1", rule_type="run_failed", team_id=seed["team_a"], scope_type="team",
                   cooldown_minutes=0, config={}, severity="critical", enabled=True, notify_on_resolve=True)
    r2 = AlertRule(name="r2", rule_type="run_timeout", team_id=seed["team_a"], scope_type="team",
                   cooldown_minutes=0, config={}, severity="warning", enabled=True)
    db_session.add_all([r1, r2])
    db_session.commit()
    now = cn_now()
    old = now - timedelta(hours=2)
    recs = [
        AlertRecord(rule_id=r1.id, event_type="run_failed", target_id=1, target_name="s1",
                    team_id=seed["team_a"], message="m1", severity=AlertSeverity.CRITICAL, status="firing",
                    fingerprint=f"{r1.id}:spider:1", occurrence_count=1, created_at=old,
                    first_seen_at=old, last_seen_at=old),
        AlertRecord(rule_id=r2.id, event_type="run_timeout", target_id=2, target_name="s2",
                    team_id=seed["team_a"], message="m2", severity=AlertSeverity.WARNING, status="resolved",
                    fingerprint=f"{r2.id}:spider:2", occurrence_count=2, created_at=now,
                    first_seen_at=now, last_seen_at=now, resolved_at=now),
    ]
    db_session.add_all(recs)
    db_session.commit()
    rec_ids = [recs[0].id, recs[1].id]

    data = client.get(f"{API}/alerts/records", headers=h).json()
    assert data["total"] == 2 and len(data["items"]) == 2
    assert data["items"][0]["id"] == rec_ids[1]  # 新的在前
    firing = client.get(f"{API}/alerts/records", params={"status": "firing"}, headers=h).json()
    assert firing["total"] == 1 and firing["items"][0]["rule_name"] == "r1"
    resolved = client.get(f"{API}/alerts/records", params={"status": "resolved"}, headers=h).json()
    assert resolved["total"] == 1 and resolved["items"][0]["occurrence_count"] == 2
    by_rule = client.get(f"{API}/alerts/records", params={"rule_id": r1.id}, headers=h).json()
    assert by_rule["total"] == 1
    by_sev = client.get(f"{API}/alerts/records", params={"severity": "critical"}, headers=h).json()
    assert by_sev["total"] == 1
    by_time = client.get(f"{API}/alerts/records", params={
        "start_time": (now - timedelta(minutes=10)).isoformat()}, headers=h).json()
    assert by_time["total"] == 1 and by_time["items"][0]["id"] == rec_ids[1]
    assert client.get(f"{API}/alerts/records", params={"status": "bad"}, headers=h).status_code == 400

    # 批量确认
    ba = client.post(f"{API}/alerts/records/batch-ack", json={"ids": rec_ids}, headers=h)
    assert ba.status_code == 200 and ba.json()["updated"] == 2
    acks = client.get(f"{API}/alerts/records", params={"acknowledged": "true"}, headers=h).json()
    assert acks["total"] == 2

    # 手动解决 + 恢复通知入队（r1.notify_on_resolve=True）
    res = client.post(f"{API}/alerts/records/{rec_ids[0]}/resolve", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "resolved" and body["resolved_at"]
    assert body["resolved_by"] == seed["alice"]
    # 未绑定渠道：不产生 outbox；幂等再次 resolve
    res2 = client.post(f"{API}/alerts/records/{rec_ids[0]}/resolve", headers=h)
    assert res2.status_code == 200 and res2.json()["status"] == "resolved"


def test_api_scope_types_and_platform_rule(client, db_session, admin_token, user_token, seed, make_spider):
    ha, hadm = auth(user_token), auth(admin_token)
    spider = make_spider()
    # 项目作用域
    r_proj = client.post(f"{API}/alerts/rules", json={
        "name": "项目规则", "rule_type": "zero_items", "team_id": seed["team_a"],
        "scope_type": "project", "project_id": spider["project_id"],
    }, headers=ha)
    assert r_proj.status_code == 201, r_proj.text
    assert r_proj.json()["scope_ref"] == {"project_id": spider["project_id"]}
    assert r_proj.json()["config"]["threshold"] == 0
    # 爬虫作用域
    r_sp = client.post(f"{API}/alerts/rules", json={
        "name": "爬虫规则", "rule_type": "items_drop", "team_id": seed["team_a"],
        "scope_type": "spider", "spider_id": spider["id"],
    }, headers=ha)
    assert r_sp.status_code == 201, r_sp.text
    assert r_sp.json()["scope_ref"] == {"spider_id": spider["id"]}
    assert r_sp.json()["config"]["percent"] == 50
    # 服务器标签作用域
    r_lbl = client.post(f"{API}/alerts/rules", json={
        "name": "标签规则", "rule_type": "node_offline", "team_id": seed["team_a"],
        "scope_type": "server_label", "scope_ref": {"env": "prod", "region": "cn"},
    }, headers=ha)
    assert r_lbl.status_code == 201 and r_lbl.json()["scope_ref"] == {"env": "prod", "region": "cn"}
    # 空标签被拒
    assert client.post(f"{API}/alerts/rules", json={
        "name": "坏标签", "rule_type": "node_offline", "team_id": seed["team_a"],
        "scope_type": "server_label", "scope_ref": {},
    }, headers=ha).status_code == 400
    # 平台级规则（team_id 为空）仅管理员
    r_plat = client.post(f"{API}/alerts/rules", json={
        "name": "平台全局", "rule_type": "run_failed", "scope_type": "team",
    }, headers=hadm)
    assert r_plat.status_code == 201, r_plat.text
    assert r_plat.json()["team_id"] is None
    assert client.post(f"{API}/alerts/rules", json={
        "name": "越权平台", "rule_type": "run_failed", "scope_type": "team",
    }, headers=ha).status_code == 403
    # 普通用户列表看不到平台规则
    names = [r["name"] for r in client.get(f"{API}/alerts/rules", headers=ha).json()["items"]]
    assert "平台全局" not in names
    admin_names = [r["name"] for r in client.get(f"{API}/alerts/rules", headers=hadm).json()["items"]]
    assert "平台全局" in admin_names


def test_outbox_real_http_failure_retries(db_session, make_spider, seed, mock_http, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "ALERT_OUTBOX_RETRY_BASE_SECONDS", 0)
    monkeypatch.setattr(settings, "ALERT_OUTBOX_MAX_ATTEMPTS", 3)
    spider_id = make_spider()["id"]
    ch = make_channel(db_session, "webhook", {"url": f"{mock_http.url}/retry"}, team_id=seed["team_a"])
    rule = make_rule(db_session, seed["team_a"], "run_failed")
    bind(db_session, rule, ch)
    mock_http.responder = lambda path, body: (500, b"internal error")
    now = cn_now()
    emit_run_event(db_session, make_run(db_session, spider_id, TaskStatus.FAILED, finished_at=now))
    consume(db_session, now=now)
    first = alert_engine.process_alert_outbox(db_session, now=now)
    assert first["retried"] == 1
    row = db_session.query(AlertOutbox).one()
    assert row.status == "pending" and row.attempts == 1 and "500" in row.last_error
    assert len(mock_http.requests) == 1

    mock_http.responder = lambda path, body: (200, b'{"ok":true}')
    second = alert_engine.process_alert_outbox(db_session, now=now)
    assert second["sent"] == 1
    db_session.refresh(row)
    assert row.status == "sent" and row.attempts == 2 and len(mock_http.requests) == 2

"""3.0 前修复（B 组）：运行计数聚合、不可用告警规则、后台作业排队 / 领取 / 陈旧回收、日志清理统一。"""
import os
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from conftest import API, auth
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.time_utils import cn_now
from app.models import (
    AlertRule, Project, ProjectJob, Schedule, ScheduleType, Server, ServerJob, Spider, TaskInstance,
    TaskStatus,
)
from app.services import alert_engine, job_queue, project_jobs, run_state
from app.services.run_counts import schedule_counts, spider_counts

S = TaskStatus


# ==================== 2) 计数从运行表聚合 ====================

def _pending_run(db, spider, schedule_id=None, status=S.PENDING):
    run = TaskInstance(spider_id=spider.id, spider_name=spider.name, project_id=spider.project_id,
                       schedule_id=schedule_id, status=status, attempt=1, created_at=cn_now())
    db.add(run)
    db.commit()
    return run.id


def test_counts_match_runs_after_concurrent_and_repeated_terminal(client, admin_token, db_session, make_spider):
    sp = make_spider()
    spider = db_session.get(Spider, sp["id"])
    sched = Schedule(project_id=spider.project_id, spider_id=spider.id, spider_name=spider.name,
                     schedule_type=ScheduleType.INTERVAL, interval_seconds=60, enabled=False)
    db_session.add(sched)
    db_session.commit()
    ids = [_pending_run(db_session, spider, sched.id, S.RUNNING) for _ in range(6)]
    targets = [S.SUCCESS, S.SUCCESS, S.SUCCESS, S.FAILED, S.TIMEOUT, S.LOST]

    def finish(run_id, to):
        db = SessionLocal()
        try:
            run_state.finish_run(db, run_id, {S.RUNNING}, to)
        finally:
            db.close()

    # 同一运行的终态回调并发到达两次（重复回调只有一次生效）
    threads = [threading.Thread(target=finish, args=(rid, to)) for rid, to in zip(ids, targets) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _pending_run(db_session, spider, sched.id)  # 一个仍在排队

    expect = {"run_count": 7, "success_count": 3, "error_count": 3}
    assert spider_counts(db_session, [spider.id])[spider.id] == expect
    assert schedule_counts(db_session, [sched.id])[sched.id] == {
        "run_count": 7, "success_count": 3, "fail_count": 3}

    # 累加列不再写入
    db_session.expire_all()
    assert (db_session.get(Spider, spider.id).success_count or 0) == 0
    assert (db_session.get(Schedule, sched.id).fail_count or 0) == 0

    # 接口字段名不变，值来自运行表
    h = auth(admin_token)
    one = client.get(f"{API}/spiders/{spider.id}", headers=h).json()
    assert {k: one[k] for k in expect} == expect
    sched_out = client.get(f"{API}/schedules/{sched.id}", headers=h).json()
    assert sched_out["run_count"] == 7


def test_spider_list_counts_single_group_by(client, admin_token, db_session, make_spider, make_project):
    project_id = make_project()["id"]
    sids = [make_spider(project_id=project_id)["id"] for _ in range(4)]
    for i, sid in enumerate(sids):
        spider = db_session.get(Spider, sid)
        for _ in range(i):
            _pending_run(db_session, spider)

    statements = []

    def capture(conn, cursor, statement, params, context, executemany):
        if "task_instance" in statement and "GROUP BY" in statement.upper():
            statements.append(statement)

    event.listen(Engine, "before_cursor_execute", capture)
    try:
        resp = client.get(f"{API}/spiders", params={"project_id": project_id}, headers=auth(admin_token))
    finally:
        event.remove(Engine, "before_cursor_execute", capture)
    assert resp.status_code == 200
    items = {it["id"]: it for it in resp.json()["items"]}
    assert [items[sid]["run_count"] for sid in sids] == [0, 1, 2, 3]
    assert len(statements) == 1  # 一次 GROUP BY，无 N+1


# ==================== 3) 不可用的告警规则类型 ====================

def test_unavailable_rule_types_rejected_and_marked(client, admin_token, db_session, seed):
    h = auth(admin_token)
    for rt in ("dead_letter", "runtime_alert"):
        resp = client.post(f"{API}/alerts/rules", json={
            "name": rt, "rule_type": rt, "team_id": seed["team_a"], "scope_type": "team"}, headers=h)
        assert resp.status_code == 400 and "暂不可用" in resp.json()["detail"]
    ok = client.post(f"{API}/alerts/rules", json={
        "name": "积压", "rule_type": "queue_backlog", "team_id": seed["team_a"], "scope_type": "team"}, headers=h)
    assert ok.status_code == 201 and ok.json()["available"] is True
    # 改成不可用类型被拒绝
    resp = client.patch(f"{API}/alerts/rules/{ok.json()['id']}", json={"rule_type": "dead_letter"}, headers=h)
    assert resp.status_code == 400

    # 已存在的旧规则保留：列表标注不可用，仍可修改其他字段
    legacy = AlertRule(name="旧死信", rule_type="dead_letter", team_id=seed["team_a"], scope_type="team",
                       config={}, severity="warning", enabled=True, threshold=0)
    db_session.add(legacy)
    db_session.commit()
    rows = {r["id"]: r for r in client.get(f"{API}/alerts/rules", params={"team_id": seed["team_a"]},
                                          headers=h).json()["items"]}
    assert rows[legacy.id]["available"] is False and rows[legacy.id]["unavailable_reason"]
    resp = client.patch(f"{API}/alerts/rules/{legacy.id}",
                        json={"rule_type": "dead_letter", "enabled": False}, headers=h)
    assert resp.status_code == 200 and resp.json()["enabled"] is False


def test_queue_backlog_reads_crawlo18_stat_key(db_session, make_spider, seed):
    from test_p4_alerts import consume, emit_run_event, firing_records, make_rule, make_run

    spider_id = make_spider()["id"]
    make_rule(db_session, seed["team_a"], "queue_backlog", config={"threshold": 100})
    # Crawlo 1.8 统计键（crawlo/extensions/log_interval.py）：queue/backlog 与 queue_size
    r = make_run(db_session, spider_id, TaskStatus.TIMEOUT, stats={"queue/backlog": 150, "queue_size": 150})
    emit_run_event(db_session, r)
    consume(db_session)
    recs = firing_records(db_session, event_type="queue_backlog")
    assert len(recs) == 1 and "150" in recs[0].message

    # 分布式合并统计（各 worker 求和）按 worker 数还原：3 个 worker 各报 50 → 50，不超过 100
    db_session.query(AlertRule).delete()
    db_session.commit()
    make_rule(db_session, seed["team_a"], "queue_backlog", name="dist", config={"threshold": 100})
    r2 = make_run(db_session, spider_id, TaskStatus.FAILED,
                  stats={"queue/backlog": 150, "worker_count": 3, "worker_summary": [{}, {}, {}]})
    rule = db_session.query(AlertRule).filter(AlertRule.name == "dist").first()
    res = alert_engine._evaluate_rule(db_session, rule, {"run": r2, "payload": {}, "event_type": "run.failed"},
                                      cn_now())
    assert res[0] is False and "50" in res[1]


# ==================== 4) 后台作业：排队 / 领取 / 陈旧回收 ====================

@pytest.fixture
def project_row(db_session, make_project):
    return db_session.get(Project, make_project()["id"])


def test_api_role_only_queues_and_worker_tick_executes(db_session, project_row, monkeypatch):
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    monkeypatch.setattr(project_jobs, "_execute", lambda db, job, log: "测试执行完成")
    job = project_jobs.create_job(db_session, project_row, "build", {}, None)
    db_session.commit()
    project_jobs.start_job(job.id)
    time.sleep(0.2)
    db_session.expire_all()
    assert db_session.get(ProjectJob, job.id).status == "pending"  # api 角色不在进程内执行
    assert job.id not in job_queue.running_ids("project")

    # scheduler 角色的作业循环领取执行
    monkeypatch.setattr(settings, "PROCESS_ROLE", "scheduler")
    out = job_queue.tick()
    assert out["project"]["started"] == [job.id]
    assert project_jobs.wait_job(job.id, 10)
    db_session.expire_all()
    done = db_session.get(ProjectJob, job.id)
    assert done.status == "succeeded" and done.message == "测试执行完成" and done.started_at is not None
    # 已领取的作业不会再被领取
    assert job_queue.tick()["project"]["started"] == []


def test_all_role_executes_immediately(db_session, project_row, monkeypatch):
    monkeypatch.setattr(settings, "PROCESS_ROLE", "all")
    monkeypatch.setattr(project_jobs, "_execute", lambda db, job, log: "ok")
    job = project_jobs.create_job(db_session, project_row, "build", {}, None)
    db_session.commit()
    project_jobs.start_job(job.id)
    assert project_jobs.wait_job(job.id, 10)
    db_session.expire_all()
    assert db_session.get(ProjectJob, job.id).status == "succeeded"


def test_stale_server_job_recovered_and_new_job_allowed(db_session, monkeypatch):
    from app.services import agent_deploy_service as deploy

    server = Server(name="stale-srv", host="10.9.9.9")
    db_session.add(server)
    db_session.commit()
    old = cn_now() - timedelta(seconds=settings.job_stale_seconds("install") + 60)
    stuck = ServerJob(server_id=server.id, type="install", status="running", params={},
                      created_at=old, started_at=old)
    fresh_running = ServerJob(server_id=server.id, type="diagnose", status="running", params={},
                              created_at=cn_now(), started_at=cn_now())
    db_session.add(stuck)
    db_session.commit()

    # 陈旧 running 存在时，创建新作业前先回收 → 不再永久拒绝
    job = deploy.create_job(db_session, server, "diagnose", {}, None)
    db_session.commit()
    db_session.expire_all()
    stuck = db_session.get(ServerJob, stuck.id)
    assert stuck.status == "failed" and "执行进程中断" in stuck.message and stuck.finished_at is not None
    assert db_session.get(ServerJob, job.id).status == "pending"

    # 未超时的 running 不回收，仍拒绝新作业
    db_session.get(ServerJob, job.id).status = "failed"
    db_session.add(fresh_running)
    db_session.commit()
    with pytest.raises(ValueError):
        deploy.create_job(db_session, server, "diagnose", {}, None)

    # 按类型覆盖阈值
    monkeypatch.setattr(settings, "JOB_STALE_SECONDS_BY_TYPE", "diagnose=60")
    assert settings.job_stale_seconds("diagnose") == 60
    assert settings.job_stale_seconds("install") == settings.JOB_STALE_SECONDS


def test_worker_tick_recovers_stale_pending_and_running(db_session, project_row, monkeypatch):
    monkeypatch.setattr(settings, "PROCESS_ROLE", "scheduler")
    old = cn_now() - timedelta(seconds=settings.JOB_STALE_SECONDS + 60)
    run_job = ProjectJob(project_id=project_row.id, type="sync", status="running", params={},
                         created_at=old, started_at=old)
    pend_job = ProjectJob(project_id=project_row.id, type="build", status="pending", params={}, created_at=old)
    db_session.add_all([run_job, pend_job])
    db_session.commit()
    out = job_queue.tick()
    assert set(out["project"]["recovered"]) == {run_job.id, pend_job.id}
    db_session.expire_all()
    assert db_session.get(ProjectJob, run_job.id).status == "failed"
    assert "未被领取" in db_session.get(ProjectJob, pend_job.id).message


# ==================== 6) 日志清理统一到 RUN_LOG_RETENTION_DAYS ====================

def test_legacy_task_logs_cleaned_by_run_log_retention(db_session, upload_dir, monkeypatch):
    from app.services import log_store

    monkeypatch.setattr(settings, "RUN_LOG_RETENTION_DAYS", 10)
    legacy = log_store.get_log_store().legacy_dir
    legacy.mkdir(parents=True, exist_ok=True)
    old_f, new_f = legacy / "task_1.log", legacy / "task_2.log"
    old_f.write_text("old", encoding="utf-8")
    new_f.write_text("new", encoding="utf-8")
    past = time.time() - 11 * 86400
    os.utime(old_f, (past, past))
    out = log_store.maintain(db_session)
    assert out["removed_legacy_logs"] == 1
    assert not old_f.exists() and new_f.exists()

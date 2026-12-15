"""V3 P1 基座：状态机（run_state）、回收（run_reaper）、并发守卫、代码版本（code_revision）、重试、调度触发记录"""
import hashlib
import gzip
import io
import tarfile
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from conftest import API, auth
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.time_utils import cn_now
from app.models import (
    CodeRevision, DeployMode, EventOutbox, Node, NodeStatus, RunWorker, Schedule, ScheduleFire,
    ScheduleType, Spider, TaskInstance, TaskStatus,
)
from app.services import code_revision as revisions
from app.services import run_state
from app.services.run_reaper import RunReaper, reap_once

# 本模块测旧执行器 / 旧节点路径：3.0 起 LEGACY_EXECUTORS 默认关闭，这里显式开启
pytestmark = pytest.mark.usefixtures("legacy_executors")


S = TaskStatus


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _get(task_id):
    db = SessionLocal()
    try:
        return db.get(TaskInstance, int(task_id))
    finally:
        db.close()


@pytest.fixture
def run_factory(db_session, make_spider):
    """run_factory(status=..., **fields) -> TaskInstance（直接落库，不派发）"""
    spider_holder = {}

    def _make(status=S.PENDING, **fields):
        if "spider_id" not in fields:
            if "id" not in spider_holder:
                spider_holder["id"] = make_spider(max_concurrent=0)["id"]
            fields["spider_id"] = spider_holder["id"]
        fields.setdefault("spider_name", "s")
        task = TaskInstance(status=status, **fields)
        db_session.add(task)
        db_session.commit()
        db_session.add(RunWorker(run_id=task.id, worker_id="w0", status=status.value))
        db_session.commit()
        return task
    return _make


@pytest.fixture
def agent_node(db_session):
    node = Node(name="agent-p1", host="10.0.0.7", connect_type="agent", status=NodeStatus.ONLINE,
                agent_token_hash=hashlib.sha256(("agent-p1-token").encode()).hexdigest())
    db_session.add(node)
    db_session.commit()
    return node


@pytest.fixture
def code_spider(make_spider, upload_dir):
    """make(files: dict, **spider_fields) -> (spider dict, code_dir)"""
    def _make(files, **fields):
        fields.setdefault("max_concurrent", 0)
        entry = fields.pop("entry_file", None)
        spider = make_spider(**fields)
        if entry:
            # 存量脚本入口爬虫（API 已不允许新建，直接写库模拟存量数据；存量仍可运行）
            from app.core.database import SessionLocal
            from app.models import Spider
            db = SessionLocal()
            try:
                db.get(Spider, spider["id"]).entry_file = entry
                db.commit()
            finally:
                db.close()
            spider["entry_file"] = entry
        code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
        code.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            p = code / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return spider, code
    return _make


def _agent_headers(node):
    # 库里只存哈希（p5_fixes）：明文即 agent_node 夹具里算哈希用的令牌
    return {"Authorization": "Bearer agent-p1-token"}


# ---------------------------------------------------------------------------
# 1) 状态机
# ---------------------------------------------------------------------------
def test_legal_transition_writes_outbox_and_worker(db_session, run_factory):
    task = run_factory(S.PENDING)
    assert run_state.transition(db_session, task.id, {S.PENDING}, S.RUNNING, process_id=123)
    t = _get(task.id)
    assert t.status == S.RUNNING and t.started_at and t.last_heartbeat_at and t.process_id == 123
    ev = db_session.query(EventOutbox).filter(EventOutbox.type == "run.running").one()
    assert ev.payload["run_id"] == task.id and ev.payload["from"] == "pending" and ev.payload["to"] == "running"
    assert ev.processed_at is None
    assert db_session.query(RunWorker).filter(RunWorker.run_id == task.id).one().status == "running"

    assert run_state.transition(db_session, task.id, {S.RUNNING}, S.SUCCESS)
    t = _get(task.id)
    assert t.status == S.SUCCESS and t.finished_at and t.duration is not None
    assert db_session.query(EventOutbox).count() == 2


def test_illegal_transitions_raise(db_session, run_factory):
    task = run_factory(S.PENDING)
    with pytest.raises(run_state.InvalidTransition):
        run_state.transition(db_session, task.id, {S.PENDING}, S.SUCCESS)  # 没启动不能成功
    with pytest.raises(run_state.InvalidTransition):
        run_state.transition(db_session, task.id, {S.SUCCESS}, S.FAILED)  # 终态不能作为起点
    with pytest.raises(run_state.InvalidTransition):
        run_state.transition(db_session, task.id, {S.STOPPING}, S.RUNNING)
    with pytest.raises(run_state.InvalidTransition):
        run_state.transition(db_session, task.id, set(), S.RUNNING)
    # from_set 不匹配：不生效、不写 outbox
    assert not run_state.transition(db_session, task.id, {S.RUNNING}, S.PAUSED)
    assert _get(task.id).status == S.PENDING
    assert db_session.query(EventOutbox).count() == 0


def test_terminal_is_never_overwritten(db_session, run_factory):
    task = run_factory(S.RUNNING)
    assert run_state.complete_run(task.id, S.SUCCESS, cn_now(), 4, 3, 0)
    assert not run_state.complete_run(task.id, S.FAILED, cn_now(), error_message="late")
    assert not run_state.complete_run(task.id, S.CANCELLED, cn_now())
    t = _get(task.id)
    assert t.status == S.SUCCESS and t.error_message is None
    # 统计新旧列双写
    assert (t.responses, t.items, t.errors) == (4, 3, 0) == (t.pages_crawled, t.items_scraped, t.errors_count)


def test_concurrent_transitions_only_one_wins(run_factory):
    task_id = run_factory(S.RUNNING).id  # 线程里不能碰主线程会话里的对象
    barrier = threading.Barrier(2)
    results = {}

    def worker(name, to):
        db = SessionLocal()
        try:
            barrier.wait()
            results[name] = run_state.transition(db, task_id, {S.RUNNING}, to)
        except Exception as e:
            results[name] = repr(e)
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=("a", S.SUCCESS)),
               threading.Thread(target=worker, args=("b", S.CANCELLED))]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    assert sorted(results.values()) == [False, True]
    winner = S.SUCCESS if results["a"] else S.CANCELLED
    assert _get(task_id).status == winner
    db = SessionLocal()
    try:
        assert db.query(EventOutbox).count() == 1
    finally:
        db.close()


def test_report_in_stopping_is_recorded_as_cancelled(db_session, run_factory):
    task = run_factory(S.RUNNING)
    assert run_state.transition(db_session, task.id, {S.RUNNING}, S.STOPPING)
    t = _get(task.id)
    assert t.desired_state == "stop" and t.desired_state_at
    # 进程因停止退出，执行器按退出码回报 FAILED → 记为 CANCELLED
    assert run_state.complete_run(task.id, S.FAILED, cn_now(), error_message="exit 143", exit_code=143)
    t = _get(task.id)
    assert t.status == S.CANCELLED and t.exit_code == 143


def test_plan_state_mapping(run_factory):
    assert run_state.plan_state(run_factory(S.PENDING)) == "QUEUED"
    assert run_state.plan_state(run_factory(S.PENDING, claimed_at=cn_now())) == "PREPARING"
    assert run_state.plan_state(run_factory(S.SUCCESS)) == "SUCCEEDED"
    assert run_state.plan_state(run_factory(S.LOST)) == "LOST"
    assert run_state.PLAN_TO_STORAGE["QUEUED"] == S.PENDING


# ---------------------------------------------------------------------------
# 2) reaper
# ---------------------------------------------------------------------------
def test_reaper_heartbeat_timeout_marks_lost(db_session, run_factory):
    from app.models import EventOutbox
    old = cn_now() - timedelta(seconds=settings.RUN_HEARTBEAT_TIMEOUT_SECONDS + 30)
    stale = run_factory(S.RUNNING, started_at=old, last_heartbeat_at=old)
    fresh = run_factory(S.RUNNING, started_at=old, last_heartbeat_at=cn_now())
    legacy = run_factory(S.RUNNING, started_at=old, created_at=old)  # 旧数据：没有心跳列，退回 started_at
    result = reap_once()
    assert set(result["lost"]) == {stale.id, legacy.id}
    t = _get(stale.id)
    assert t.status == S.LOST and t.failure_class == "heartbeat_lost" and "心跳超期" in t.error_message
    assert _get(fresh.id).status == S.RUNNING
    # V3 P4：告警事件统一写入 event_outbox（不再有进程内 publish）
    events = db_session.query(EventOutbox).filter(EventOutbox.type == "run.lost").all()
    assert stale.id in [e.payload["run_id"] for e in events]
    # 再跑一轮不重复处理
    assert reap_once()["lost"] == []


def test_reaper_queue_and_prepare_timeouts(db_session, run_factory, monkeypatch):
    monkeypatch.setattr(settings, "RUN_QUEUE_TIMEOUT_SECONDS", 600)
    monkeypatch.setattr(settings, "RUN_PREPARE_TIMEOUT_SECONDS", 900)
    long_ago = cn_now() - timedelta(minutes=20)
    queued = run_factory(S.PENDING, queued_at=long_ago, created_at=long_ago)
    queued_recent = run_factory(S.PENDING, queued_at=cn_now())
    preparing_ok = run_factory(S.PENDING, queued_at=long_ago, claimed_at=cn_now() - timedelta(minutes=5))
    preparing_stuck = run_factory(S.PENDING, queued_at=long_ago - timedelta(minutes=20),
                                  claimed_at=cn_now() - timedelta(minutes=16))
    result = reap_once()
    assert result["queue_timeout"] == [queued.id]
    assert result["prepare_timeout"] == [preparing_stuck.id]
    t = _get(queued.id)
    assert t.status == S.FAILED and t.failure_class == "no_capacity"
    assert _get(preparing_stuck.id).failure_class == "prepare_timeout"
    assert _get(queued_recent.id).status == S.PENDING
    assert _get(preparing_ok.id).status == S.PENDING  # 已领取的不按排队超时判


def test_reaper_stopping_grace(db_session, run_factory, monkeypatch):
    monkeypatch.setattr(settings, "RUN_STOP_GRACE_SECONDS", 60)
    asked = cn_now() - timedelta(seconds=90)
    alive = run_factory(S.STOPPING, desired_state="stop", desired_state_at=asked,
                        last_heartbeat_at=asked + timedelta(seconds=30))
    silent = run_factory(S.STOPPING, desired_state="stop", desired_state_at=asked,
                         last_heartbeat_at=asked - timedelta(seconds=5))
    within = run_factory(S.STOPPING, desired_state="stop", desired_state_at=cn_now(),
                         last_heartbeat_at=cn_now())
    result = reap_once()
    assert result["stop_cancelled"] == [alive.id] and result["stop_lost"] == [silent.id]
    assert _get(alive.id).status == S.CANCELLED and _get(alive.id).finish_reason == "stop_grace_expired"
    assert _get(silent.id).status == S.LOST and _get(silent.id).failure_class == "stop_unconfirmed"
    assert _get(within.id).status == S.STOPPING


def test_reaper_startup_grace_skips_heartbeat_checks(run_factory):
    old = cn_now() - timedelta(hours=1)
    task = run_factory(S.RUNNING, started_at=old, last_heartbeat_at=old)
    reaper = RunReaper()  # 刚启动：宽限期内不判 LOST（等 Agent 重新上报心跳）
    assert reaper.tick()["lost"] == []
    assert _get(task.id).status == S.RUNNING
    reaper.started_at = cn_now() - timedelta(seconds=settings.RUN_HEARTBEAT_TIMEOUT_SECONDS + 1)
    assert reaper.tick()["lost"] == [task.id]


def test_executor_heartbeat_updates_run_and_worker(db_session, run_factory):
    task = run_factory(S.RUNNING)
    assert run_state.heartbeat(task.id)
    assert _get(task.id).last_heartbeat_at is not None
    assert db_session.query(RunWorker).filter(RunWorker.run_id == task.id).one().last_heartbeat_at
    done = run_factory(S.SUCCESS)
    assert not run_state.heartbeat(done.id)  # 终态不再接受心跳


# ---------------------------------------------------------------------------
# 3) 并发守卫
# ---------------------------------------------------------------------------
def test_concurrency_guard_ignores_zombies(client, admin_token, db_session, code_spider, agent_node):
    spider, _ = code_spider({"run.py": "print(1)\n"}, max_concurrent=1)
    old = cn_now() - timedelta(seconds=settings.RUN_HEARTBEAT_TIMEOUT_SECONDS + 60)
    zombie = TaskInstance(spider_id=spider["id"], spider_name="s", status=S.RUNNING,
                          started_at=old, last_heartbeat_at=old, created_at=old)
    db_session.add(zombie)
    db_session.commit()
    body = {"spider_id": str(spider["id"]), "node_id": str(agent_node.id)}
    resp = client.post(f"{API}/execution/tasks", json=body, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text  # 僵尸不占名额
    resp = client.post(f"{API}/execution/tasks", json=body, headers=auth(admin_token))
    assert resp.status_code == 400 and "并发守卫" in resp.json()["detail"]  # 排队中的新任务占名额


def test_concurrent_dispatch_respects_limit(db_session, code_spider, agent_node, seed):
    from app.models import User
    from app.services.task_service import create_and_run_task
    spider, _ = code_spider({"run.py": "print(1)\n"}, max_concurrent=1)
    node_id, spider_id = agent_node.id, spider["id"]  # 线程里不能碰主线程会话里的对象
    barrier = threading.Barrier(4)
    outcomes = []

    def worker():
        db = SessionLocal()
        try:
            actor = db.get(User, seed["admin"])
            barrier.wait()
            create_and_run_task(db, spider_id=spider_id, node_id=node_id, actor=actor)
            outcomes.append("ok")
        except ValueError as e:
            outcomes.append(str(e))
        except Exception as e:  # 其他异常也记下来，断言里能看到
            outcomes.append(f"ERROR {e!r}")
        finally:
            db.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert outcomes.count("ok") == 1, outcomes
    assert db_session.query(TaskInstance).filter(TaskInstance.spider_id == spider["id"]).count() == 1


# ---------------------------------------------------------------------------
# 4) 代码版本
# ---------------------------------------------------------------------------
def test_pack_is_deterministic_and_content_addressed(tmp_path):
    src = tmp_path / "proj"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("A = 1\n")
    (src / "run.py").write_text("print(1)\n")
    first = revisions.pack_directory(str(src), tmp_path / "out")
    # 修改时间、缓存、.git、日志不影响摘要
    time.sleep(0.01)
    (src / "run.py").write_text("print(1)\n")
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "x.pyc").write_bytes(b"\0")
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref")
    (src / "logs").mkdir()
    (src / "logs" / "a.txt").write_text("x")
    (src / "crawl.log").write_text("x")
    second = revisions.pack_directory(str(src), tmp_path / "out")
    assert first.digest == second.digest
    assert first.tmp_path.read_bytes() == second.tmp_path.read_bytes()  # 压缩后的文件也一致
    # 摘要 = 未压缩 tar 流的 sha256；顶层目录 code/
    raw = gzip.decompress(first.tmp_path.read_bytes())
    assert hashlib.sha256(raw).hexdigest() == first.digest
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        names = tar.getnames()
        assert names == ["code", "code/pkg", "code/pkg/a.py", "code/run.py"]
        assert all(m.mtime == revisions.FIXED_MTIME and m.uid == 0 for m in tar.getmembers())
    # 内容变化 → 新摘要
    (src / "pkg" / "a.py").write_text("A = 2\n")
    assert revisions.pack_directory(str(src), tmp_path / "out").digest != first.digest


def test_snapshot_reuses_revision_for_same_content(db_session, code_spider):
    spider, code = code_spider({"run.py": "print(1)\n"})
    sp = db_session.get(Spider, spider["id"])
    r1 = revisions.snapshot_spider(db_session, sp)
    r2 = revisions.snapshot_spider(db_session, sp)
    assert r1.id == r2.id and r1.seq == 1
    (code / "run.py").write_text("print(2)\n")
    r3 = revisions.snapshot_spider(db_session, sp)
    assert r3.id != r1.id and r3.seq == 2 and r3.digest != r1.digest
    assert revisions.artifact_path(r1).exists() and revisions.artifact_path(r3).exists()
    assert len(list(revisions.artifacts_dir().glob("*.tar.gz"))) == 2


def test_dispatch_pins_revision_and_runs_dispatched_code(client, admin_token, code_spider):
    """派发后立即修改代码目录：任务仍运行派发时的版本（本地执行器从代码包解出的工作目录运行）"""
    import app.services.local_executor as le
    le._local_executor = None
    script = "import time\ntime.sleep(1.0)\nprint('DATA=' + open('data.txt').read().strip(), flush=True)\n"
    spider, code = code_spider({"main.py": script, "data.txt": "OLD"}, entry_file="main.py")
    resp = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"])}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["id"]
    (code / "data.txt").write_text("NEW")
    (code / "main.py").write_text("print('DATA=CHANGED', flush=True)\n")

    deadline = time.time() + 20
    while time.time() < deadline and _get(task_id).status not in run_state.TERMINAL_STATUSES:
        time.sleep(0.1)
    t = _get(task_id)
    assert t.status == S.SUCCESS, t.error_message
    logs = client.get(f"{API}/execution/tasks/{task_id}/logs", headers=auth(admin_token)).json()["logs"]
    assert "DATA=OLD" in logs and "NEW" not in logs and "CHANGED" not in logs
    assert t.revision_id and t.trigger == "manual" and t.attempt == 1 and t.team_id is not None
    assert t.project_id == spider["project_id"] and t.queued_at and t.claimed_at
    assert (revisions.run_workdir(task_id) / "code" / "data.txt").read_text() == "OLD"
    detail = client.get(f"{API}/execution/tasks/{task_id}", headers=auth(admin_token)).json()
    assert detail["revision_id"] == t.revision_id and len(detail["code_digest"]) == 64
    le._local_executor = None


def test_agent_downloads_pinned_revision(client, admin_token, code_spider, agent_node):
    spider, code = code_spider({"run.py": "print('v1')\n"})
    resp = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"]), "node_id": str(agent_node.id)},
                       headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["id"]
    (code / "run.py").write_text("print('v2')\n")  # 派发后修改

    h = _agent_headers(agent_node)
    claimed = client.get(f"{API}/nodes/agent/tasks", params={"node_id": agent_node.id}, headers=h).json()["task"]
    assert claimed["task_id"] == task_id and len(claimed["code_digest"]) == 64
    assert claimed["env"]["CRAWLOPILOT_TASK_TIMEOUT"] == "3600"
    t = _get(task_id)
    assert t.status == S.RUNNING and t.claimed_at and t.last_heartbeat_at

    code_resp = client.get(f"{API}/nodes/agent/tasks/{task_id}/code", params={"node_id": agent_node.id}, headers=h)
    assert code_resp.status_code == 200
    assert code_resp.headers["X-Code-Digest"] == claimed["code_digest"]
    raw = gzip.decompress(code_resp.content)
    assert hashlib.sha256(raw).hexdigest() == claimed["code_digest"]  # N14：真实内容摘要
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        assert tar.extractfile("code/run.py").read() == b"print('v1')\n"

    # 停止：desired_state=stop → STOPPING，Agent 轮询 /status 看到 stop_requested，回报 cancelled
    assert client.post(f"{API}/execution/tasks/{task_id}/stop", headers=auth(admin_token)).json()["status"] == "stopping"
    st = client.get(f"{API}/nodes/agent/tasks/{task_id}/status", params={"node_id": agent_node.id}, headers=h).json()
    assert st["stop_requested"] is True and st["status"] == "stopping"
    rep = client.post(f"{API}/nodes/agent/tasks/{task_id}/report",
                      json={"node_id": agent_node.id, "status": "failed", "error_message": "killed"}, headers=h)
    assert rep.status_code == 200
    assert _get(task_id).status == S.CANCELLED


def test_retry_reuses_revision_unless_latest_requested(client, admin_token, db_session, code_spider, agent_node):
    spider, code = code_spider({"run.py": "print('v1')\n"})
    body = {"spider_id": str(spider["id"]), "node_id": str(agent_node.id)}
    first = client.post(f"{API}/execution/tasks", json=body, headers=auth(admin_token)).json()["id"]
    orig = _get(first)
    run_state.finish_run(db_session, first, {S.PENDING}, S.FAILED, error_message="x")
    (code / "run.py").write_text("print('v2')\n")

    resp = client.post(f"{API}/execution/tasks/{first}/retry", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    retry = _get(resp.json()["task_id"])
    assert retry.revision_id == orig.revision_id
    assert (retry.trigger, retry.retry_of_run_id, retry.attempt) == ("retry", first, 2)
    assert retry.node_id == agent_node.id

    run_state.finish_run(db_session, retry.id, {S.PENDING}, S.CANCELLED)
    resp = client.post(f"{API}/execution/tasks/{first}/retry", params={"use_latest_code": "true"},
                       headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    latest = _get(resp.json()["task_id"])
    assert latest.revision_id != orig.revision_id
    assert db_session.get(CodeRevision, latest.revision_id).seq == 2


def test_retry_inherits_schedule_slot_and_bumps_attempt(client, admin_token, db_session, code_spider,
                                                        agent_node, seed):
    spider, _ = code_spider({"run.py": "print(1)\n"})
    sched = Schedule(project_id=spider["project_id"], spider_id=spider["id"], spider_name="s",
                     schedule_type=ScheduleType.INTERVAL, interval_seconds=60, node_id=agent_node.id,
                     max_concurrency=5, created_by=seed["admin"])
    db_session.add(sched)
    db_session.commit()
    from app.services import schedule_engine
    slot = cn_now().replace(microsecond=0)
    res = schedule_engine.fire_direct(sched.id, slot)
    assert res["ok"], res
    origin = _get(res["task_id"])
    assert (origin.trigger, origin.scheduled_for, origin.expected_run_at) == ("schedule", slot, slot)
    run_state.finish_run(db_session, origin.id, {S.PENDING}, S.FAILED)

    attempts = []
    for _ in range(2):  # 对同一个原任务重试两次：attempt 2、3（不撞唯一约束）
        resp = client.post(f"{API}/execution/tasks/{origin.id}/retry", headers=auth(admin_token))
        assert resp.status_code == 200, resp.text
        r = _get(resp.json()["task_id"])
        assert (r.schedule_id, r.scheduled_for) == (sched.id, slot)
        attempts.append(r.attempt)
        run_state.finish_run(db_session, r.id, {S.PENDING}, S.FAILED)
    assert attempts == [2, 3]
    fires = db_session.query(ScheduleFire).filter(ScheduleFire.schedule_id == sched.id).all()
    assert [(f.outcome, f.run_id) for f in fires] == [("created", origin.id)]


def test_schedule_slot_unique_but_null_allows_many(db_session, run_factory, make_spider, seed):
    spider = make_spider(max_concurrent=0)
    for _ in range(3):  # 手动运行：schedule_id / scheduled_for 为空，任意多个
        run_factory(S.SUCCESS, spider_id=spider["id"])
    sched = Schedule(project_id=spider["project_id"], spider_id=spider["id"], spider_name="s",
                     schedule_type=ScheduleType.INTERVAL, interval_seconds=60)
    db_session.add(sched)
    db_session.commit()
    slot = cn_now().replace(microsecond=0)
    for _ in range(2):  # run-now：scheduled_for 为空，也不受约束
        run_factory(S.SUCCESS, spider_id=spider["id"], schedule_id=sched.id)
    run_factory(S.SUCCESS, spider_id=spider["id"], schedule_id=sched.id, scheduled_for=slot, attempt=1)
    run_factory(S.SUCCESS, spider_id=spider["id"], schedule_id=sched.id, scheduled_for=slot, attempt=2)
    with pytest.raises(IntegrityError):
        db_session.add(TaskInstance(spider_id=spider["id"], schedule_id=sched.id, scheduled_for=slot,
                                    attempt=1, status=S.PENDING))
        db_session.commit()
    db_session.rollback()


def test_schedule_fire_records_skipped_overlap(db_session, code_spider, agent_node, seed):
    from app.services.scheduler_service import SchedulerService
    spider, _ = code_spider({"run.py": "print(1)\n"})
    sched = Schedule(project_id=spider["project_id"], spider_id=spider["id"], spider_name="s",
                     schedule_type=ScheduleType.INTERVAL, interval_seconds=60, node_id=agent_node.id,
                     max_concurrency=1, created_by=seed["admin"])
    db_session.add(sched)
    db_session.commit()
    svc = SchedulerService()
    assert svc.run_now(sched.id)["ok"]
    blocked = svc.run_now(sched.id)
    assert not blocked["ok"] and blocked["blocked"]
    outcomes = [f.outcome for f in db_session.query(ScheduleFire).order_by(ScheduleFire.id).all()]
    assert outcomes == ["created", "skipped_overlap"]


def test_gc_purges_old_unreferenced_revisions(db_session, code_spider, monkeypatch):
    monkeypatch.setattr(settings, "CODE_REVISION_RETENTION_DAYS", 30)
    spider, code = code_spider({"run.py": "print(1)\n"})
    sp = db_session.get(Spider, spider["id"])
    old = revisions.snapshot_spider(db_session, sp)
    (code / "run.py").write_text("print(2)\n")
    pinned = revisions.snapshot_spider(db_session, sp)
    (code / "run.py").write_text("print(3)\n")
    latest = revisions.snapshot_spider(db_session, sp)
    long_ago = cn_now() - timedelta(days=40)
    for rev in (old, pinned, latest):
        rev.last_used_at = long_ago
    db_session.add(TaskInstance(spider_id=sp.id, status=S.RUNNING, revision_id=pinned.id))
    db_session.commit()

    stats = revisions.gc(db_session)
    db_session.expire_all()
    assert stats["revisions_purged"] == 1 and stats["artifacts_deleted"] >= 1
    assert db_session.get(CodeRevision, old.id).status == "purged"
    assert not revisions.artifact_path(old).exists()
    assert db_session.get(CodeRevision, pinned.id).status == "ready"  # 被活跃运行引用
    assert db_session.get(CodeRevision, latest.id).status == "ready"  # 最新版本
    with pytest.raises(revisions.RevisionUnavailable):
        revisions.ensure_available(db_session.get(CodeRevision, old.id))

    # 内容回到旧版本：重新打包后版本复活
    (code / "run.py").write_text("print(1)\n")
    again = revisions.snapshot_spider(db_session, sp)
    assert again.id == old.id and again.status == "ready" and revisions.artifact_path(again).exists()


def test_gc_removes_finished_workdirs(db_session, run_factory, monkeypatch):
    monkeypatch.setattr(settings, "RUN_WORKDIR_RETENTION_HOURS", 1)
    done = run_factory(S.SUCCESS, finished_at=cn_now() - timedelta(hours=2))
    active = run_factory(S.RUNNING)
    for t in (done, active):
        d = revisions.run_workdir(t.id)
        d.mkdir(parents=True, exist_ok=True)
        (d / "x").write_text("1")
    revisions.gc(db_session)
    assert not revisions.run_workdir(done.id).exists()
    assert revisions.run_workdir(active.id).exists()

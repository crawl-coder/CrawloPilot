"""Agent 协议 v1 契约测试（docs/designs/agent-protocol-v1.md）：用 TestClient 模拟 Agent。

覆盖：注册幂等与过期、令牌错误 401、426 版本门槛、领取原子性与响应丢失重发、长轮询不占连接、
事件去重 / 乱序 / 租约失效、日志 offset、代码包访问范围与 Range、对账（少报 → LOST、多报 → kill_runs）、
排空、停止指令与确认、成败判定、令牌轮换宽限、reaper 的服务器离线与失联宽限。
"""
import threading
import time
import uuid
from datetime import timedelta

import pytest
from pathlib import Path

from conftest import API, auth
from app.api.agent_v1 import routes as agent_routes
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.time_utils import cn_now
from app.models import (
    DeployMode, EventOutbox, RunEvent, RunWorker, Server, Spider, TaskInstance, TaskStatus,
)
from app.services import agent_v1 as svc
from app.services import code_revision as revisions
from app.services.crawlo_command import argv_from_command
from app.services.run_reaper import reap_once

S = TaskStatus
V1 = "/api/agent/v1"
GOOD_VERSION = "1.0.0"


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _get(model, pk):
    db = SessionLocal()
    try:
        return db.get(model, pk)
    finally:
        db.close()


def _update(model, pk, **values):
    db = SessionLocal()
    try:
        db.query(model).filter(model.id == pk).update(values, synchronize_session=False)
        db.commit()
    finally:
        db.close()


class Agent:
    """模拟一个 Agent（只做协议动作，不跑进程）"""

    def __init__(self, client, server_id, agent_id=None, version=GOOD_VERSION):
        self.client = client
        self.server_id = server_id
        self.agent_id = agent_id or f"agent-{uuid.uuid4().hex[:12]}"
        self.version = version
        self.token = None
        self.boot_id = uuid.uuid4().hex
        self.seq = 0
        self.event_seq = {}

    def headers(self, token=None):
        h = {"X-Agent-Version": self.version, "X-Agent-Protocol": "1"}
        tok = token or self.token
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        return h

    def enroll(self, enroll_token, agent_id=None):
        return self.client.post(f"{V1}/enroll", json={"agent_id": agent_id or self.agent_id,
                                                      "agent_version": self.version, "hostname": "h1"},
                                headers={"Authorization": f"Bearer {enroll_token}"})

    def hello(self, runs=None, **extra):
        body = {"agent_id": self.agent_id, "boot_id": self.boot_id, "agent_version": self.version,
                "protocol_version": 1, "os": "Linux", "arch": "x86_64",
                "capabilities": {"runtimes": ["venv"], "pythons": ["3.11"]},
                "slots_total": 2, "resources": {"cpu_percent": 1.0}, "runs": runs or [], **extra}
        return self.client.post(f"{V1}/hello", json=body, headers=self.headers())

    def heartbeat(self, runs=None, acks=None, seq=None):
        if seq is None:
            self.seq += 1
            seq = self.seq
        body = {"boot_id": self.boot_id, "seq": seq, "resources": {"cpu_percent": 2.0},
                "slots": {"total": 2, "used": 0}, "runs": runs or [], "acks": acks or []}
        return self.client.post(f"{V1}/heartbeat", json=body, headers=self.headers())

    def claim(self, wait_s=0, holding=None, slots_free=None):
        body = {"wait_s": wait_s, "holding": holding or []}
        if slots_free is not None:
            body["slots_free"] = slots_free
        return self.client.post(f"{V1}/runs/claim", json=body, headers=self.headers())

    def event(self, run_id, etype, data=None, attempt=1, seq=None):
        if seq is None:
            seq = self.event_seq.get(run_id, 0) + 1
        self.event_seq[run_id] = max(self.event_seq.get(run_id, 0), seq)
        return self.client.post(f"{V1}/runs/{run_id}/events",
                                json={"attempt": attempt, "events": [{"seq": seq, "type": etype, "data": data or {}}]},
                                headers=self.headers())

    def logs(self, run_id, offset, data: bytes, attempt=1):
        h = self.headers()
        h["Content-Type"] = "application/octet-stream"
        return self.client.put(f"{V1}/runs/{run_id}/logs?attempt={attempt}&offset={offset}", content=data, headers=h)


@pytest.fixture
def make_server(db_session):
    counter = {"n": 0}

    def _make(**fields):
        counter["n"] += 1
        server = Server(name=fields.pop("name", f"srv-{counter['n']}"), host=f"10.0.0.{counter['n']}", **fields)
        db_session.add(server)
        db_session.commit()
        return server.id
    return _make


@pytest.fixture
def enroll_token(client, admin_token):
    def _issue(server_id, **body):
        resp = client.post(f"{API}/servers/{server_id}/enroll-token", json=body or None, headers=auth(admin_token))
        assert resp.status_code == 200, resp.text
        return resp.json()["enroll_token"]
    return _issue


@pytest.fixture
def agent_factory(client, make_server, enroll_token):
    """agent_factory(**server_fields) -> 已注册、已 hello 的 Agent"""
    def _make(hello=True, **server_fields):
        sid = make_server(**server_fields)
        agent = Agent(client, sid)
        resp = agent.enroll(enroll_token(sid))
        assert resp.status_code == 200, resp.text
        agent.token = resp.json()["token"]
        if hello:
            r = agent.hello()
            assert r.status_code == 200, r.text
        return agent
    return _make


@pytest.fixture
def queued_run(db_session, make_spider, upload_dir, seed):
    """queued_run(**fields) -> run_id：带代码包（crawlo.cfg 在子目录 proj/）的排队运行（v1 Agent 模式、未指定服务器）"""
    holder = {}

    def _make(spider_fields=None, **fields):
        key = repr(sorted((spider_fields or {}).items()))
        if key not in holder:
            spider = make_spider(max_concurrent=0, **(spider_fields or {}))
            code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
            (code / "proj").mkdir(parents=True, exist_ok=True)
            (code / "proj" / "crawlo.cfg").write_text("[settings]\ndefault = proj.settings\n")
            (code / "proj" / "spiders.py").write_text("print('hi')\n")
            sp = db_session.get(Spider, spider["id"])
            rev = revisions.snapshot_spider(db_session, sp)
            holder[key] = (spider, rev.id)
        spider, rev_id = holder[key]
        now = cn_now()
        values = dict(team_id=seed["team_a"], project_id=spider["project_id"], spider_id=spider["id"],
                      spider_name=spider["name"], revision_id=rev_id, status=S.PENDING, desired_state="run",
                      deploy_mode=DeployMode.AGENT, queued_at=now, created_at=now, attempt=1,
                      timeout_seconds=600, env={"FOO": "bar"}, legacy_args="-s LOG_LEVEL=INFO")
        values.update(fields)
        run = TaskInstance(**values)
        db_session.add(run)
        db_session.commit()
        db_session.add(RunWorker(run_id=run.id, worker_id="w0", status="pending"))
        db_session.commit()
        return run.id
    return _make


def _claim_run(agent, run_id=None, ack=True):
    """领取一个运行；ack=True 时随即发 accepted（否则下一次领取会重发它）"""
    resp = agent.claim()
    assert resp.status_code == 200, resp.text
    spec = resp.json()["run"]
    assert spec is not None, resp.json()
    if run_id is not None:
        assert spec["run_id"] == run_id
    if ack:
        assert agent.event(spec["run_id"], "accepted").status_code == 200
    return spec


def _start(agent, run_id):
    _claim_run(agent, run_id)
    r = agent.event(run_id, "started", {"pid": 4242})
    assert r.status_code == 200 and r.json()["run_status"] == "running", r.text


# ---------------------------------------------------------------------------
# 注册与令牌
# ---------------------------------------------------------------------------
def test_enroll_token_admin_only(client, make_server, user_token, admin_token):
    sid = make_server()
    assert client.post(f"{API}/servers/{sid}/enroll-token", headers=auth(user_token)).status_code == 403
    resp = client.post(f"{API}/servers/{sid}/enroll-token", headers=auth(admin_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["enroll_token"].startswith("cpe_") and body["expires_at"]
    srv = _get(Server, sid)
    assert srv.enroll_token_hash == svc.sha256_hex(body["enroll_token"])  # 只存哈希
    assert body["enroll_token"] not in str(srv.__dict__)


def test_enroll_idempotent_then_consumed(client, make_server, enroll_token):
    sid = make_server()
    tok = enroll_token(sid)
    agent = Agent(client, sid)
    r1 = agent.enroll(tok)
    assert r1.status_code == 200, r1.text
    r2 = agent.enroll(tok)  # 第一次响应"丢失"后重试：同一台服务器，重新签发
    assert r2.status_code == 200 and r2.json()["server_id"] == r1.json()["server_id"] == sid
    t1, t2 = r1.json()["token"], r2.json()["token"]
    assert t1 != t2 and t1.startswith("cpn_") and r1.json()["token_prefix"] == r2.json()["token_prefix"]
    # 旧的那张作废，新的可用
    agent.token = t1
    assert agent.hello().status_code == 401
    # 另一个 agent_id 拿同一张注册令牌
    assert Agent(client, sid).enroll(tok).json()["code"] == "enroll_token_used"
    agent.token = t2
    assert agent.hello().status_code == 200
    # hello 之后注册令牌失效
    r3 = agent.enroll(tok)
    assert r3.status_code == 401 and r3.json()["code"] == "enroll_token_invalid"
    srv = _get(Server, sid)
    assert srv.agent_state == "online" and srv.agent_id == agent.agent_id and srv.token_hash != t2


def test_enroll_expired_and_invalid(client, make_server, enroll_token):
    sid = make_server()
    tok = enroll_token(sid)
    _update(Server, sid, enroll_expires_at=cn_now() - timedelta(seconds=1))
    r = Agent(client, sid).enroll(tok)
    assert r.status_code == 401 and r.json()["code"] == "enroll_token_expired"
    r = Agent(client, sid).enroll("cpe_nope")
    assert r.status_code == 401 and r.json()["code"] == "enroll_token_invalid"
    tok = enroll_token(sid)
    r = Agent(client, sid, agent_id="bad id!").enroll(tok)
    assert r.status_code in (409, 422)


def test_token_errors_401(client, agent_factory):
    agent = agent_factory()
    good = agent.token
    for token, code in ((None, "token_missing"), ("garbage", "token_invalid"),
                        ("cpn_zzzzzzzzzz_x", "token_invalid"), (good[:-3] + "abc", "token_invalid")):
        h = agent.headers()
        h.pop("Authorization")
        if token:
            h["Authorization"] = f"Bearer {token}"
        resp = client.post(f"{V1}/heartbeat", json={"boot_id": agent.boot_id, "seq": 1}, headers=h)
        assert resp.status_code == 401, (token, resp.text)
        assert resp.json()["code"] == code
    # 用户 JWT 不能当节点令牌
    h = agent.headers()
    h["Authorization"] = "Bearer " + "x.y.z"
    assert client.post(f"{V1}/runs/claim", json={}, headers=h).status_code == 401


def test_version_gate_426(client, agent_factory):
    agent = agent_factory(hello=False)
    agent.version = "0.2.0"
    r = agent.hello()
    assert r.status_code == 426, r.text
    body = r.json()
    assert body["code"] == "agent_upgrade_required" and body["min_agent_version"] == settings.AGENT_MIN_VERSION
    assert "release_url" in body
    assert _get(Server, agent.server_id).agent_state == "incompatible"
    assert agent.claim().status_code == 426
    # 协议版本不支持
    agent.version = GOOD_VERSION
    r = agent.hello(protocol_version=2)
    assert r.status_code == 426 and r.json()["code"] == "protocol_unsupported"
    assert agent.hello().status_code == 200
    # 版本过低的心跳照常接受（运行中的任务继续上报），服务器标为 incompatible 并要求升级；领取仍 426
    agent.version = "0.9.9"
    r = agent.heartbeat()
    assert r.status_code == 200, r.text
    assert r.json()["upgrade_required"] is True
    assert _get(Server, agent.server_id).agent_state == "incompatible"
    assert agent.claim().status_code == 426


def test_token_rotation_grace(client, agent_factory):
    agent = agent_factory()
    old = agent.token
    r = client.post(f"{V1}/token/rotate", headers=agent.headers())
    assert r.status_code == 200, r.text
    new1 = r.json()["token"]
    assert r.json()["prev_token_expires_at"]
    # 宽限期内旧令牌仍可用；轮换响应"丢失"时用旧令牌重试：再签一张，未用过的 new1 作废
    r = client.post(f"{V1}/token/rotate", headers=agent.headers(old))
    assert r.status_code == 200
    new2 = r.json()["token"]
    assert agent.heartbeat().status_code == 200  # agent.token 仍是 old
    agent.token = new1
    assert agent.heartbeat().status_code == 401
    agent.token = new2
    assert agent.heartbeat().status_code == 200
    # 新令牌首次使用后旧令牌立即失效
    agent.token = old
    assert agent.heartbeat().status_code == 401
    # 宽限期过期
    agent.token = new2
    r = client.post(f"{V1}/token/rotate", headers=agent.headers())
    new3 = r.json()["token"]
    _update(Server, agent.server_id, prev_token_expires_at=cn_now() - timedelta(seconds=1))
    assert agent.heartbeat().status_code == 401
    agent.token = new3
    assert agent.heartbeat().status_code == 200
    from app.models import AuditLog
    db = SessionLocal()
    try:
        rows = db.query(AuditLog).filter(AuditLog.action == "server.agent.token_rotate").all()
        assert len(rows) == 3 and all(r.actor_type == "agent" for r in rows)
        assert all("cpn_" not in str(r.changes or "") + str(r.detail or "") for r in rows)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# hello / heartbeat
# ---------------------------------------------------------------------------
def test_hello_updates_server_and_heartbeat_seq(client, agent_factory):
    agent = agent_factory()
    srv = _get(Server, agent.server_id)
    assert srv.agent_state == "online" and srv.boot_id == agent.boot_id and srv.slots_reported == 2
    assert srv.capabilities["runtimes"] == ["venv"] and srv.capabilities["arch"] == "x86_64"
    assert srv.agent_version == GOOD_VERSION and srv.protocol_version == 1
    r = agent.heartbeat(seq=5)
    assert r.status_code == 200 and r.json()["stale"] is False
    r = agent.heartbeat(seq=3)  # 乱序：丢弃
    assert r.json()["stale"] is True
    assert _get(Server, agent.server_id).heartbeat_seq == 5
    # boot_id 不一致：要求重新 hello
    agent.boot_id = uuid.uuid4().hex
    r = agent.heartbeat(seq=6)
    assert r.status_code == 409 and r.json()["code"] == "hello_required"
    assert agent.hello().status_code == 200
    assert agent.heartbeat(seq=1).json()["stale"] is False  # 新的启动从头计数


# ---------------------------------------------------------------------------
# 领取
# ---------------------------------------------------------------------------
def test_claim_returns_structured_spec(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    spec = _claim_run(agent, rid)
    assert spec["attempt"] == 1 and spec["mode"] == "standalone"
    cmd = spec["command"]
    assert cmd["kind"] == "crawlo" and cmd["fresh"] is True
    assert cmd["settings"]["STATS_RECORD_DIR"] == "${RUN_DIR}/stats"
    assert cmd["settings"]["CRON_ENABLED"] == "False"
    assert "STATS_BACKEND" not in cmd["settings"]
    assert cmd["args"] == ["-s", "LOG_LEVEL=INFO"]
    assert spec["cwd_rel"] == "proj"
    assert spec["env"]["FOO"] == "bar" and spec["env"]["CRAWLOPILOT_RUN_ID"] == str(rid)
    assert spec["env"]["CRAWLOPILOT_TASK_TIMEOUT"] == "600"
    assert spec["limits"]["timeout_s"] == 600 and spec["limits"]["stop_grace_s"] >= 5
    assert spec["artifact"]["sha256"] and spec["artifact"]["url"].endswith(spec["artifact"]["sha256"])
    argv = argv_from_command(cmd, "/venv/bin/python", "/runs/1")
    assert argv == ["/venv/bin/python", "-m", "crawlo.cli", "run", spec["spider"], "--fresh",
                    "-s", "CRON_ENABLED=False", "-s", "STATS_RECORD_DIR=/runs/1/stats", "-s", "LOG_LEVEL=INFO"]
    run = _get(TaskInstance, rid)
    assert run.server_id == agent.server_id and run.claimed_at and run.status == S.PENDING
    db = SessionLocal()
    try:
        assert db.query(EventOutbox).filter(EventOutbox.type == "run.claimed").count() == 1
    finally:
        db.close()
    # 断点恢复不带 --fresh
    rid2 = queued_run(trigger="resume")
    spec2 = _claim_run(agent, rid2)
    assert spec2["command"]["fresh"] is False


def test_claim_atomic_between_servers(client, agent_factory, queued_run, monkeypatch):
    a, b = agent_factory(), agent_factory()
    rid = queued_run()
    barrier = threading.Barrier(2, timeout=5)
    real = svc.capability_ok

    def slow_capability(server, run):
        barrier.wait()  # 两个服务器都已读到同一个候选，再同时去领取
        return real(server, run)

    monkeypatch.setattr(svc, "capability_ok", slow_capability)
    results = {}

    def go(name, agent):
        results[name] = svc.claim_once(SessionLocal, agent.server_id, None, [])

    threads = [threading.Thread(target=go, args=(n, ag)) for n, ag in (("a", a), ("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    winners = [n for n, r in results.items() if r["run"] is not None]
    assert len(winners) == 1, results
    winner = a if winners[0] == "a" else b
    assert _get(TaskInstance, rid).server_id == winner.server_id


def test_claim_redelivers_same_attempt_until_ack(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    first = _claim_run(agent, rid, ack=False)
    # 响应丢失：Agent 不知道自己领到了，再次领取 → 同一个 (run_id, attempt)
    again = agent.claim()
    assert again.json()["run"]["run_id"] == rid and again.json()["redelivered"] is True
    assert again.json()["run"]["attempt"] == first["attempt"]
    assert again.json()["run"]["claimed_at"] == first["claimed_at"]
    # 已持有（holding）则不重发
    r = agent.claim(holding=[{"run_id": rid, "attempt": 1}])
    assert r.json()["run"] is None
    # 发出 accepted 之后也不再重发
    assert agent.event(rid, "accepted").status_code == 200
    assert agent.claim().json()["run"] is None


def test_claim_long_poll_timeout_does_not_hold_connections(client, agent_factory, monkeypatch):
    agent = agent_factory()
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 0.1)
    samples = []
    real_sleep = agent_routes._sleep

    async def watching_sleep(t):
        samples.append(engine.pool.checkedout())
        await real_sleep(t)
        samples.append(engine.pool.checkedout())

    monkeypatch.setattr(agent_routes, "_sleep", watching_sleep)
    baseline = engine.pool.checkedout()
    t0 = time.monotonic()
    r = agent.claim(wait_s=1)
    elapsed = time.monotonic() - t0
    assert r.status_code == 200 and r.json()["run"] is None and r.json()["drain"] is False
    assert 0.9 <= elapsed < 5
    assert len(samples) >= 4
    assert max(samples) <= baseline, (baseline, samples)  # 等待期间没有任何会话持有连接
    # 上限：wait_s 超过 AGENT_CLAIM_MAX_WAIT_SECONDS 时按上限
    monkeypatch.setattr(settings, "AGENT_CLAIM_MAX_WAIT_SECONDS", 0)
    t0 = time.monotonic()
    agent.claim(wait_s=30)
    assert time.monotonic() - t0 < 1


def test_long_poll_wakes_when_run_queued(client, agent_factory, queued_run, monkeypatch):
    agent = agent_factory()
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 0.05)
    holder = {}

    def later():
        time.sleep(0.3)
        holder["rid"] = queued_run()

    t = threading.Thread(target=later)
    t.start()
    r = agent.claim(wait_s=5)
    t.join()
    assert r.json()["run"] and r.json()["run"]["run_id"] == holder["rid"]


def test_claim_selection_rules(client, agent_factory, queued_run, seed):
    a = agent_factory()
    b = agent_factory(team_id=seed["team_b"])
    # 指定服务器的运行只能由它领取
    rid_for_a = queued_run(server_id=a.server_id)
    assert b.claim().json()["run"] is None
    # 团队 B 专属服务器看不到团队 A 的运行
    rid_any = queued_run()
    assert b.claim().json()["run"] is None
    # 旧执行面（绑定 node 或非 agent 模式）的运行不会被 v1 领取
    queued_run(deploy_mode=DeployMode.LOCAL)
    got = [_claim_run(a)["run_id"], _claim_run(a)["run_id"]]
    assert got == [rid_for_a, rid_any]  # 指定本服务器的优先
    assert a.claim().json()["run"] is None  # 槽位（2）已满；本地模式的不领


def test_claim_respects_slots_and_spider_limit(client, agent_factory, queued_run, db_session):
    agent = agent_factory()
    r1 = queued_run(spider_fields={"name": "limited"})
    r2 = queued_run(spider_fields={"name": "limited"})
    spider_id = _get(TaskInstance, r1).spider_id
    _update(Spider, spider_id, max_concurrent=1)
    assert _claim_run(agent)["run_id"] == r1
    assert agent.claim().json()["run"] is None  # 爬虫并发上限 1
    _update(Spider, spider_id, max_concurrent=0)
    assert agent.claim(slots_free=0).json()["run"] is None  # Agent 说自己没有空槽
    assert _claim_run(agent)["run_id"] == r2


def test_drain(client, agent_factory, queued_run, admin_token):
    agent = agent_factory()
    rid = queued_run()
    _update(Server, agent.server_id, admin_state="draining")
    r = agent.claim(wait_s=5)
    assert r.json() == {"run": None, "redelivered": False, "drain": True}
    assert _get(TaskInstance, rid).claimed_at is None
    assert agent.heartbeat().json()["drain"] is True
    _update(Server, agent.server_id, admin_state="active")
    assert agent.heartbeat().json()["drain"] is False
    # 旧的"进入维护"接口同时写 admin_state，Agent 据此排空
    resp = client.post(f"{API}/servers/{agent.server_id}/maintenance", headers=auth(admin_token))
    assert resp.status_code == 200
    assert _get(Server, agent.server_id).admin_state == "maintenance"
    assert agent.heartbeat().json()["drain"] is True
    client.post(f"{API}/servers/{agent.server_id}/recover", headers=auth(admin_token))
    assert _get(Server, agent.server_id).admin_state == "active"


# ---------------------------------------------------------------------------
# 代码包
# ---------------------------------------------------------------------------
def test_artifact_only_for_own_active_run(client, agent_factory, queued_run):
    a, b = agent_factory(), agent_factory()
    rid = queued_run()
    spec = _claim_run(a, rid)
    url = f"{V1}/artifacts/{spec['artifact']['sha256']}"
    r = client.get(url, headers=a.headers())
    assert r.status_code == 200 and r.headers["etag"] == f'"{spec["artifact"]["sha256"]}"'
    full = r.content
    assert len(full) == spec["artifact"]["size"]
    r = client.get(url, headers={**a.headers(), "Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == full[:10]
    assert r.headers["content-range"].startswith("bytes 0-9/")
    r = client.get(url, headers={**a.headers(), "Range": "bytes=10-"})
    assert r.status_code == 206 and r.content == full[10:]
    assert client.get(url, headers={**a.headers(), "If-None-Match": f'"{spec["artifact"]["sha256"]}"'}).status_code == 304
    # 别的服务器、随便一个摘要、运行结束后：404
    assert client.get(url, headers=b.headers()).status_code == 404
    assert client.get(f"{V1}/artifacts/{'0' * 64}", headers=a.headers()).status_code == 404
    a.event(rid, "accepted")
    a.event(rid, "finished", {"exit_code": 0, "reason": "finished"})
    assert client.get(url, headers=a.headers()).status_code == 404


# ---------------------------------------------------------------------------
# 事件
# ---------------------------------------------------------------------------
def test_events_dedup_out_of_order_and_lease(client, agent_factory, queued_run):
    a, b = agent_factory(), agent_factory()
    rid = queued_run()
    _claim_run(a, rid, ack=False)
    assert a.event(rid, "accepted", seq=1).json()["results"] == [{"seq": 1, "result": "applied"}]
    assert a.event(rid, "accepted", seq=1).json()["results"] == [{"seq": 1, "result": "duplicate"}]
    r = a.event(rid, "started", {"pid": 1}, seq=3)
    assert r.json()["results"][0]["result"] == "applied" and r.json()["run_status"] == "running"
    # 乱序：比已应用的最大 seq 小 → 记录但不应用
    r = a.event(rid, "paused", seq=2)
    assert r.json()["results"] == [{"seq": 2, "result": "stale"}]
    assert _get(TaskInstance, rid).status == S.RUNNING
    # 批量：按 seq 排序处理
    r = client.post(f"{V1}/runs/{rid}/events", headers=a.headers(), json={"attempt": 1, "events": [
        {"seq": 5, "type": "resumed", "data": {}}, {"seq": 4, "type": "paused", "data": {}}]})
    assert [x["result"] for x in r.json()["results"]] == ["applied", "applied"]
    assert _get(TaskInstance, rid).status == S.RUNNING
    # 租约：attempt 不符 / 不属于本服务器
    r = a.event(rid, "preparing", attempt=2, seq=6)
    assert r.status_code == 409 and r.json()["code"] == "lease_lost"
    r = b.event(rid, "preparing", seq=6)
    assert r.status_code == 409 and r.json()["code"] == "lease_lost"
    # 结束；重发同一条 finished → duplicate（200）；之后的新事件 → 409
    r = a.event(rid, "finished", {"exit_code": 0, "reason": "finished"}, seq=7)
    assert r.json()["run_status"] == "success"
    r = a.event(rid, "finished", {"exit_code": 0, "reason": "finished"}, seq=7)
    assert r.status_code == 200 and r.json()["results"] == [{"seq": 7, "result": "duplicate"}]
    r = a.event(rid, "preparing", seq=8)
    assert r.status_code == 409 and r.json()["run_status"] == "success"
    db = SessionLocal()
    try:
        # 1, 3, 2(stale), 4, 5, 7；409 的不落库
        assert db.query(RunEvent).filter(RunEvent.run_id == rid).count() == 6
    finally:
        db.close()


@pytest.mark.parametrize("data,status,failure_class,reason", [
    ({"exit_code": 0, "reason": "finished"}, "success", None, "finished"),
    ({"exit_code": 0, "reason": "closespider_timeout"}, "success", None, "closespider_timeout"),
    ({"exit_code": 0, "reason": "error"}, "failed", "crawl_error", "error"),
    ({"exit_code": 0, "stats": {"spider": "s", "timestamp": "t", "stats": {"reason": "error"}}},
     "failed", "crawl_error", "error"),
    ({"exit_code": 1, "reason": "finished"}, "failed", "exit_code", "finished"),
    ({"exit_code": -9, "timed_out": True}, "timeout", "timeout", None),
    ({"exit_code": None, "failure_class": "env_error", "error_message": "pip failed"}, "failed", "env_error", None),
])
def test_finished_judgement(client, agent_factory, queued_run, data, status, failure_class, reason):
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    agent.event(rid, "accepted")
    if data.get("failure_class") != "env_error":
        agent.event(rid, "started", {"pid": 7})
    r = agent.event(rid, "finished", data)
    assert r.status_code == 200 and r.json()["run_status"] == status, r.text
    run = _get(TaskInstance, rid)
    assert run.failure_class == failure_class and run.finish_reason == reason
    assert run.exit_code == data.get("exit_code")


def test_finished_stores_stats_and_columns(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    agent.event(rid, "accepted")
    # 没有单独的 started（启动即退出）：先进 RUNNING 再结束
    record = {"spider": "s", "timestamp": "2026-12-15T00:00:00", "stats": {
        "reason": "finished", "crawlo:response_received_count": 10, "item_successful_count": 7,
        "request_scheduler_count": 12, "response_total_bytes": 2048, "log_count/ERROR": 1}}
    r = agent.event(rid, "finished", {"exit_code": 0, "stats": record})
    assert r.json()["run_status"] == "success", r.text
    run = _get(TaskInstance, rid)
    assert run.stats["response_received_count"] == 10 and run.stats["reason"] == "finished"
    assert (run.requests, run.responses, run.items, run.errors, run.bytes) == (12, 10, 7, 1, 2048)
    assert (run.pages_crawled, run.items_scraped, run.errors_count) == (10, 7, 1)
    assert run.started_at and run.finished_at and run.finish_reason == "finished"


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------
def test_logs_offsets(client, agent_factory, queued_run, upload_dir, monkeypatch, db_session):
    from app.services.log_store import get_log_store
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    r = agent.logs(rid, 0, b"abc")
    assert r.status_code == 200 and r.json() == {"next_offset": 3, "truncated": False}
    # 契约：v1 日志上传走 LogStore，落在 logs/{yyyymm}/run_{id}/w0.log（run_worker.log_path 记相对路径）
    from app.models import RunWorker
    store = get_log_store()
    rel = store.relative_path(rid, "w0")
    assert rel.endswith(f"/run_{rid}/w0.log") and len(rel) == len("202601/run_0/w0.log")
    assert Path(settings.UPLOAD_DIR, "logs", rel).read_bytes() == b"abc"
    w = db_session.query(RunWorker).filter(RunWorker.run_id == rid).first()
    assert w.log_path == rel
    r = agent.logs(rid, 0, b"abc")  # 整块重发
    assert r.json()["next_offset"] == 3
    r = agent.logs(rid, 1, b"bcdef")  # 部分重叠
    assert r.json()["next_offset"] == 6
    r = agent.logs(rid, 10, b"xyz")  # 空洞
    assert r.status_code == 409 and r.json()["code"] == "log_offset_mismatch" and r.json()["expected_offset"] == 6
    assert get_log_store().read(rid, "w0", 0, 1 << 20) == b"abcdef"
    r = agent.logs(rid, 6, b"g", attempt=2)
    assert r.status_code == 409 and r.json()["code"] == "lease_lost"
    # 单任务上限：超出部分丢弃，写一次截断标记；offset 照常前进
    monkeypatch.setattr(settings, "AGENT_RUN_LOG_MAX_BYTES", 8)
    r = agent.logs(rid, 6, b"ghijk")
    assert r.json() == {"next_offset": 11, "truncated": True}
    r = agent.logs(rid, 11, b"lmn")
    assert r.json() == {"next_offset": 14, "truncated": True}
    content = get_log_store().read(rid, "w0", 0, 1 << 20)
    assert content.startswith(b"abcdefgh") and content.count("已丢弃".encode()) == 1
    # 单块上限
    monkeypatch.setattr(settings, "AGENT_LOG_CHUNK_MAX_BYTES", 4)
    r = agent.logs(rid, 14, b"0123456789")
    assert r.status_code == 413 and r.json()["code"] == "log_chunk_too_large"
    # 终态之后仍可补传日志；别的服务器不行
    agent.event(rid, "accepted")
    agent.event(rid, "finished", {"exit_code": 0, "reason": "finished"})
    assert agent.logs(rid, 14, b"zz").status_code == 200
    other = agent_factory()
    assert other.logs(rid, 16, b"zz").status_code == 409


def _replica_session_factory():
    """模拟另一个 API 副本：独立 engine / 连接池（同一个库文件），不共享本进程的会话与连接"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    eng = create_engine(engine.url, connect_args={"check_same_thread": False, "timeout": 30})
    return eng, sessionmaker(bind=eng, autocommit=False, autoflush=False)


def _isolated_log_stores(monkeypatch):
    """每个线程一个 LocalLogStore 实例、进程内锁改为空操作：模拟多个副本只共享数据库与文件系统"""
    import contextlib
    from app.services import log_store as ls
    root = ls.get_log_store().root
    local = threading.local()

    def _store():
        if not hasattr(local, "store"):
            local.store = ls.LocalLogStore(root=root)
            local.store._lock = lambda run_id, worker: contextlib.nullcontext()
        return local.store
    monkeypatch.setattr(ls, "get_log_store", _store)
    return _store


def test_logs_concurrent_replicas_no_duplicates(client, agent_factory, queued_run, upload_dir, monkeypatch):
    """两个"副本"（独立 engine + 独立 LogStore、无共享进程内锁）同时为同一运行追加同一串日志块：
    以数据库行锁 + 条件 UPDATE 串行，最终文件恰好是完整内容一次、offset 正确、无重复 / 错位。"""
    from app.services import log_store as ls
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    _isolated_log_stores(monkeypatch)
    real_append = ls.LocalLogStore.append

    def slow_append(self, *a, **kw):  # 拉长"读 offset → 写文件 → 推进 offset"的窗口，放大竞争
        time.sleep(0.002)
        return real_append(self, *a, **kw)
    monkeypatch.setattr(ls.LocalLogStore, "append", slow_append)

    chunks = [(f"line-{i:04d} " + "x" * 40 + "\n").encode() for i in range(40)]
    expected = b"".join(chunks)
    errors, results = [], []

    def replica(seed_order):
        eng, Session = _replica_session_factory()
        try:
            offset = 0
            pos = 0
            while pos < len(expected):
                # 与 Agent 一样按 offset 切块上传；两个副本交错收到同一 Agent 的重试
                body = expected[offset:offset + 50 + seed_order * 7]
                db = Session()
                try:
                    out = svc.append_logs(db, agent.server_id, rid, 1, offset, body)
                    offset = out["next_offset"]
                except svc.AgentError as e:
                    if e.status_code != 409 or e.code != "log_offset_mismatch":
                        raise
                    offset = e.extra["expected_offset"]
                finally:
                    db.close()
                pos = offset
            results.append(offset)
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
        finally:
            eng.dispose()

    threads = [threading.Thread(target=replica, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    assert results == [len(expected)] * 2
    assert ls.LocalLogStore().read(rid, "w0", 0, 1 << 20) == expected
    w = _get_w0(rid)
    assert w.log_bytes == len(expected)


def _get_w0(rid):
    db = SessionLocal()
    try:
        return db.query(RunWorker).filter(RunWorker.run_id == rid, RunWorker.worker_id == "w0").one()
    finally:
        db.close()


def test_logs_offset_conflict_and_duplicate_idempotent(client, agent_factory, queued_run, upload_dir):
    from app.services.log_store import get_log_store
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    db = SessionLocal()
    try:
        assert svc.append_logs(db, agent.server_id, rid, 1, 0, b"hello ") == {"next_offset": 6, "truncated": False}
        # offset 超过已确认值 → 409 + expected_offset
        with pytest.raises(svc.AgentError) as ei:
            svc.append_logs(db, agent.server_id, rid, 1, 9, b"zzz")
        assert ei.value.status_code == 409 and ei.value.code == "log_offset_mismatch"
        assert ei.value.extra["expected_offset"] == 6
        # 同一请求重复多次：幂等
        for _ in range(3):
            assert svc.append_logs(db, agent.server_id, rid, 1, 6, b"world")["next_offset"] == 11
        assert svc.append_logs(db, agent.server_id, rid, 1, 0, b"hello world")["next_offset"] == 11
    finally:
        db.close()
    assert get_log_store().read(rid, "w0", 0, 1 << 20) == b"hello world"
    assert _get_w0(rid).log_bytes == 11


def test_logs_commit_failure_then_retry_consistent(client, agent_factory, queued_run, upload_dir):
    """写文件成功、提交失败：库中 offset 不动；重试时按库中 offset 截掉残留再写，最终与一次成功相同"""
    from app.services.log_store import get_log_store
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    db = SessionLocal()
    try:
        assert svc.append_logs(db, agent.server_id, rid, 1, 0, b"abc")["next_offset"] == 3
    finally:
        db.close()

    db = SessionLocal()
    real_commit = db.commit

    def failing_commit():
        raise RuntimeError("模拟提交失败（连接断开）")
    db.commit = failing_commit
    try:
        with pytest.raises(RuntimeError):
            svc.append_logs(db, agent.server_id, rid, 1, 3, b"def")
    finally:
        db.commit = real_commit
        db.close()
    # 文件里已有残留，库中 offset 仍是 3
    assert get_log_store().read(rid, "w0", 0, 1 << 20) == b"abcdef"
    assert _get_w0(rid).log_bytes == 3
    # Agent 没拿到成功响应，原样重试（也可能先被别的副本以不同切块收到）
    db = SessionLocal()
    try:
        assert svc.append_logs(db, agent.server_id, rid, 1, 3, b"def")["next_offset"] == 6
        assert svc.append_logs(db, agent.server_id, rid, 1, 6, b"gh")["next_offset"] == 8
    finally:
        db.close()
    assert get_log_store().read(rid, "w0", 0, 1 << 20) == b"abcdefgh"
    assert _get_w0(rid).log_bytes == 8


def test_logs_conditional_update_conflict(client, agent_factory, queued_run, upload_dir, monkeypatch):
    """条件 UPDATE 落空（读到 offset 之后行被改动，模拟锁失效）→ 409 + 库中 offset；
    本次写进文件的字节不算数，下一次追加按库中 offset 截掉后重写"""
    from app.services.log_store import get_log_store
    agent = agent_factory()
    rid = queued_run()
    _claim_run(agent, rid)
    db = SessionLocal()
    try:
        assert svc.append_logs(db, agent.server_id, rid, 1, 0, b"abc")["next_offset"] == 3
        real_lock = svc._lock_log_offset

        def racing_lock(d, pk):
            value = real_lock(d, pk)
            # 读完之后行被改动（同一事务里改，避免与持锁的本会话互等）→ 条件 UPDATE 必然落空
            d.execute(svc.update(RunWorker).where(RunWorker.id == pk).values(log_bytes=RunWorker.log_bytes + 100))
            return value
        monkeypatch.setattr(svc, "_lock_log_offset", racing_lock)
        with pytest.raises(svc.AgentError) as ei:
            svc.append_logs(db, agent.server_id, rid, 1, 3, b"XYZ")
        assert ei.value.code == "log_offset_mismatch" and ei.value.extra["expected_offset"] == 3
        monkeypatch.setattr(svc, "_lock_log_offset", real_lock)
        assert _get_w0(rid).log_bytes == 3
        assert get_log_store().read(rid, "w0", 0, 1 << 20) == b"abcXYZ"  # 残留，未确认
        assert svc.append_logs(db, agent.server_id, rid, 1, 3, b"def")["next_offset"] == 6
    finally:
        db.close()
    assert get_log_store().read(rid, "w0", 0, 1 << 20) == b"abcdef"


# ---------------------------------------------------------------------------
# 指令与对账
# ---------------------------------------------------------------------------
def test_stop_command_ack_and_cancel(client, agent_factory, queued_run, admin_token):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    resp = client.post(f"{API}/execution/tasks/{rid}/stop", headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["status"] == "stopping", resp.text
    running = [{"run_id": rid, "attempt": 1, "state": "running", "pid": 4242}]
    cmds = agent.heartbeat(runs=running).json()["commands"]
    assert len(cmds) == 1 and cmds[0]["type"] == "stop" and cmds[0]["run_id"] == rid
    assert cmds[0]["grace_s"] == svc.stop_grace_seconds()
    # 未确认 → 重发同一个 ID；确认后不再下发
    again = agent.heartbeat(runs=running).json()["commands"]
    assert again[0]["id"] == cmds[0]["id"]
    stopping = [{"run_id": rid, "attempt": 1, "state": "stopping", "pid": 4242}]
    assert agent.heartbeat(runs=stopping, acks=[cmds[0]["id"]]).json()["commands"] == []
    assert agent.heartbeat(runs=stopping).json()["commands"] == []
    # 进程因停止退出：无论退出码，记 CANCELLED
    r = agent.event(rid, "finished", {"exit_code": -15, "reason": "shutdown", "stopped": True})
    assert r.json()["run_status"] == "cancelled"
    assert _get(TaskInstance, rid).failure_class is None


def test_stop_escalates_to_kill_after_grace(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    db = SessionLocal()
    try:
        from app.services import run_state
        assert run_state.transition(db, rid, {S.RUNNING}, S.STOPPING)
    finally:
        db.close()
    _update(TaskInstance, rid, desired_state_at=cn_now() - timedelta(seconds=svc.stop_grace_seconds() + 60))
    cmds = agent.heartbeat(runs=[{"run_id": rid, "attempt": 1, "state": "stopping"}]).json()["commands"]
    assert [c["type"] for c in cmds] == ["kill"]


def test_pause_resume_commands(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    _update(TaskInstance, rid, desired_state="pause")
    running = [{"run_id": rid, "attempt": 1, "state": "running"}]
    cmds = agent.heartbeat(runs=running).json()["commands"]
    assert [c["type"] for c in cmds] == ["pause"]
    assert agent.event(rid, "paused").json()["run_status"] == "paused"
    assert agent.heartbeat(runs=running).json()["commands"] == []
    _update(TaskInstance, rid, desired_state="run")
    cmds = agent.heartbeat(runs=[{"run_id": rid, "attempt": 1, "state": "paused"}]).json()["commands"]
    assert [c["type"] for c in cmds] == ["resume"]
    assert agent.event(rid, "resumed").json()["run_status"] == "running"


def test_reconcile_missing_runs_become_lost(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    unacked = queued_run()
    _claim_run(agent, unacked, ack=False)  # 领取后还没确认：不计入少报（等 claim 重发）
    assert agent.heartbeat(runs=[]).status_code == 200
    assert _get(TaskInstance, rid).status == S.RUNNING
    # 中间上报一次：计数清零
    agent.heartbeat(runs=[{"run_id": rid, "attempt": 1, "state": "running"}])
    agent.heartbeat(runs=[])
    assert _get(TaskInstance, rid).status == S.RUNNING
    agent.heartbeat(runs=[])
    run = _get(TaskInstance, rid)
    assert run.status == S.LOST and run.failure_class == "agent_missing"
    assert _get(TaskInstance, unacked).status == S.PENDING


def test_reconcile_extra_runs_get_kill(client, agent_factory, queued_run, admin_token):
    a, b = agent_factory(), agent_factory()
    mine = queued_run()
    _start(a, mine)
    others = queued_run()
    _claim_run(b, others)
    cancelled = queued_run()
    _claim_run(a, cancelled)
    # 准备中被用户取消（PENDING → CANCELLED）
    assert client.post(f"{API}/execution/tasks/{cancelled}/stop", headers=auth(admin_token)).json()["status"] == "cancelled"
    runs = [
        {"run_id": mine, "attempt": 1, "state": "running"},
        {"run_id": mine + 10_000, "attempt": 1, "state": "running"},
        {"run_id": others, "attempt": 1, "state": "running"},
        {"run_id": cancelled, "attempt": 1, "state": "preparing"},
    ]
    kills = {k["run_id"]: k for k in a.heartbeat(runs=runs).json()["kill_runs"]}
    assert set(kills) == {mine + 10_000, others, cancelled}
    assert kills[mine + 10_000]["reason"] == "unknown" and kills[mine + 10_000]["action"] == "kill"
    assert kills[others]["reason"] == "not_assigned"
    assert kills[cancelled]["action"] == "cancel" and kills[cancelled]["reason"] == "cancelled"
    # 进程已结束（exited）的不再下发
    runs[1]["state"] = "exited"
    kills = {k["run_id"] for k in a.heartbeat(runs=runs).json()["kill_runs"]}
    assert mine + 10_000 not in kills
    # hello 同样对账
    assert any(k["run_id"] == others for k in a.hello(runs=runs).json()["kill_runs"])


# ---------------------------------------------------------------------------
# reaper
# ---------------------------------------------------------------------------
def test_reaper_server_offline_then_lost(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    now = cn_now()
    # 单任务心跳早已超期，但服务器在线：P1 的单任务判定不作用于 v1 运行
    _update(TaskInstance, rid, last_heartbeat_at=now - timedelta(hours=1))
    out = reap_once(now=now)
    assert rid not in out["lost"] and _get(TaskInstance, rid).status == S.RUNNING
    # 服务器心跳超时 → offline + 事件；运行保持
    _update(Server, agent.server_id, last_heartbeat_at=now - timedelta(seconds=settings.AGENT_OFFLINE_AFTER_SECONDS + 5))
    out = reap_once(now=now)
    assert out["server_offline"] == [agent.server_id]
    assert _get(Server, agent.server_id).agent_state == "offline"
    assert _get(TaskInstance, rid).status == S.RUNNING
    db = SessionLocal()
    try:
        assert db.query(EventOutbox).filter(EventOutbox.type == "server.offline").count() == 1
    finally:
        db.close()
    assert reap_once(now=now)["server_offline"] == []  # 只记一次
    # 超过失联宽限期 → LOST(server_lost)
    later = now + timedelta(seconds=settings.AGENT_LOST_GRACE_SECONDS + 60)
    out = reap_once(now=later)
    assert out["server_lost"] == [rid]
    run = _get(TaskInstance, rid)
    assert run.status == S.LOST and run.failure_class == "server_lost"
    # 恢复心跳：online，并记 server.online
    assert agent.heartbeat().status_code == 200
    assert _get(Server, agent.server_id).agent_state == "online"


def test_reaper_stopping_waits_while_server_offline(client, agent_factory, queued_run):
    from app.services import run_state
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    db = SessionLocal()
    try:
        run_state.transition(db, rid, {S.RUNNING}, S.STOPPING)
    finally:
        db.close()
    now = cn_now() + timedelta(seconds=settings.RUN_STOP_GRACE_SECONDS + 5)
    _update(Server, agent.server_id, agent_state="offline")
    out = reap_once(now=now)
    assert rid not in out["stop_lost"] + out["stop_cancelled"]
    assert _get(TaskInstance, rid).status == S.STOPPING
    _update(Server, agent.server_id, agent_state="online", last_heartbeat_at=now)
    out = reap_once(now=now)
    assert rid in out["stop_lost"] + out["stop_cancelled"]


def test_release_download(client, agent_factory):
    agent = agent_factory()
    r = client.get(f"{V1}/releases/latest", headers=agent.headers())
    assert r.status_code == 200 and r.headers["x-release-sha256"] and b"AGENT_VERSION" in r.content
    assert client.get(f"{V1}/releases/9.9.9", headers=agent.headers()).status_code == 404
    assert client.get(f"{V1}/releases/latest").status_code == 401


def test_server_serialization_has_no_secrets(client, agent_factory, admin_token):
    agent = agent_factory()
    r = client.get(f"{API}/servers/{agent.server_id}", headers=auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert body["agent"]["state"] == "online" and body["admin_state"] == "active"
    assert "token_hash" not in str(body) and agent.token not in str(body)

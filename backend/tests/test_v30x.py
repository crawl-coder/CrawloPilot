"""3.0.x：指令随 claim 长轮询下发（协议 6.4）与分布式 worker 打散（协议 16.1）。

- 契约：want_commands 时响应带 commands、新指令提前返回、seen_commands 不提前返回、排空时照常等指令、
  slots_free=0 不分配新任务、旧请求（不带 want_commands）响应不变；
- 时延：用户停止 / 暂停后，挂起中的长轮询被进程内事件唤醒，< 3 秒收到指令（轮询间隔设得很长，证明不是轮询到的）；
  多副本兜底：直接改库（不经唤醒）时按轮询间隔收到；
- Agent 客户端：claim 请求带 want_commands / seen_commands；槽位满时以 slots_free=0 收指令；claim 与心跳
  收到同一指令只执行一次；旧控制面（响应无 commands）退回只靠心跳；
- 打散：两台服务器各领一个 worker；只有一台服务器时等待 DISTRIBUTED_SPREAD_WAIT_SECONDS 后也能领完；0 = 不打散。
"""
import threading
import time
from datetime import timedelta

import pytest

from agent_loader import load_agent_v1
from conftest import API, auth
from app.core.config import settings
from app.core.database import SessionLocal
from app.models import RunWorker, TaskInstance, TaskStatus
from app.services import agent_wake

from test_agent_protocol_v1 import (  # noqa: F401
    V1, _claim_run, _start, _update, agent_factory, enroll_token, make_server, queued_run,
)
from test_p4_distributed import REDIS_URL, SeqAgent, _conn, _post_run  # noqa: F401
from test_runs_api_p2 import coded_spider, no_legacy_dispatch  # noqa: F401

S = TaskStatus
agentmod = load_agent_v1()


def _claim_cmds(agent, wait_s=0, seen=None, slots_free=None):
    body = {"wait_s": wait_s, "holding": [], "want_commands": True, "seen_commands": seen or []}
    if slots_free is not None:
        body["slots_free"] = slots_free
    return agent.client.post(f"{V1}/runs/claim", json=body, headers=agent.headers())


class _BgClaim:
    """后台线程里发一次长轮询，记录耗时与响应"""

    def __init__(self, agent, **kw):
        self.result = None
        self.elapsed = None
        self._t = threading.Thread(target=self._run, args=(agent, kw), daemon=True)

    def _run(self, agent, kw):
        t0 = time.monotonic()
        self.result = _claim_cmds(agent, **kw)
        self.elapsed = time.monotonic() - t0

    def start(self, server_id):
        self._t.start()
        deadline = time.monotonic() + 5
        while agent_wake.waiting_count(server_id) == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert agent_wake.waiting_count(server_id) >= 1, "长轮询没有挂起"
        return self

    def join(self, timeout=30):
        self._t.join(timeout)
        assert self.result is not None, "长轮询没有返回"
        return self


# ===========================================================================
# 1. 指令随 claim 下发
# ===========================================================================
def test_claim_without_want_commands_unchanged(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    r = agent.claim()
    assert r.status_code == 200 and "commands" not in r.json() and "_new_commands" not in r.json()


def test_claim_commands_field_and_seen(client, admin_token, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    r = _claim_cmds(agent)
    assert r.status_code == 200 and r.json()["commands"] == [] and "_new_commands" not in r.json()
    assert client.post(f"{API}/runs/{rid}/stop", headers=auth(admin_token)).status_code == 200
    cmds = _claim_cmds(agent).json()["commands"]
    assert [c["type"] for c in cmds] == ["stop"] and cmds[0]["run_id"] == rid
    # 已见过的指令不会让长轮询提前返回（仍在响应里，直到心跳确认）
    t0 = time.monotonic()
    again = _claim_cmds(agent, wait_s=1, seen=[cmds[0]["id"]]).json()
    assert time.monotonic() - t0 >= 0.9
    assert [c["id"] for c in again["commands"]] == [cmds[0]["id"]]
    # 心跳确认后不再下发
    assert agent.heartbeat(runs=[{"run_id": rid, "attempt": 1, "state": "stopping"}],
                           acks=[cmds[0]["id"]]).status_code == 200
    assert _claim_cmds(agent).json()["commands"] == []


def test_claim_slots_free_zero_listens_without_new_runs(client, agent_factory, queued_run):
    agent = agent_factory()
    rid = queued_run()
    r = _claim_cmds(agent, slots_free=0)
    assert r.json()["run"] is None and r.json()["commands"] == []
    with SessionLocal() as db:
        assert db.get(TaskInstance, rid).claimed_at is None


def test_stop_wakes_pending_long_poll_fast(client, admin_token, agent_factory, queued_run, monkeypatch):
    """停止请求 → 挂起中的长轮询 < 3 秒带着 stop 返回（轮询间隔 20 秒，只能是被唤醒的）"""
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 20)
    monkeypatch.setattr(settings, "AGENT_CLAIM_MAX_WAIT_SECONDS", 25)
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    bg = _BgClaim(agent, wait_s=25, slots_free=0).start(agent.server_id)
    time.sleep(0.2)
    t0 = time.monotonic()
    assert client.post(f"{API}/runs/{rid}/stop", headers=auth(admin_token)).status_code == 200
    bg.join()
    latency = time.monotonic() - t0
    body = bg.result.json()
    assert [c["type"] for c in body["commands"]] == ["stop"], body
    assert latency < 3, latency
    assert agent_wake.waiting_count(agent.server_id) == 0  # 返回后注销
    print(f"\n[v30x] 停止请求到 claim 收到 stop：{latency:.3f}s")


def test_pause_and_resume_wake_long_poll(client, admin_token, agent_factory, queued_run, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 20)
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    bg = _BgClaim(agent, wait_s=25, slots_free=0).start(agent.server_id)
    t0 = time.monotonic()
    r = client.post(f"{API}/execution/tasks/{rid}/pause", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    bg.join()
    assert time.monotonic() - t0 < 3
    cmd = bg.result.json()["commands"][0]
    assert cmd["type"] == "pause"
    assert agent.heartbeat(runs=[{"run_id": rid, "attempt": 1, "state": "running"}], acks=[cmd["id"]]).status_code == 200
    assert agent.event(rid, "paused").status_code == 200
    bg = _BgClaim(agent, wait_s=25, slots_free=0, seen=[cmd["id"]]).start(agent.server_id)
    t0 = time.monotonic()
    assert client.post(f"{API}/execution/tasks/{rid}/resume", headers=auth(admin_token)).status_code == 200
    bg.join()
    assert time.monotonic() - t0 < 3
    assert [c["type"] for c in bg.result.json()["commands"]] == ["resume"]


def test_other_server_not_woken(client, admin_token, agent_factory, queued_run, monkeypatch):
    """只唤醒持有该运行的服务器：另一台服务器的长轮询照常等到超时"""
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 20)
    a = agent_factory()
    b = agent_factory()
    rid = queued_run(server_id=a.server_id)
    _start(a, rid)
    bg = _BgClaim(b, wait_s=2, slots_free=0).start(b.server_id)
    assert client.post(f"{API}/runs/{rid}/stop", headers=auth(admin_token)).status_code == 200
    bg.join()
    assert bg.elapsed >= 1.8 and bg.result.json()["commands"] == []


def test_db_poll_fallback_without_wake(client, agent_factory, queued_run, monkeypatch):
    """多 API 副本兜底：desired_state 在别的进程里被改（这里直接改库、不触发唤醒）→ 按轮询间隔收到"""
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 0.3)
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    bg = _BgClaim(agent, wait_s=10, slots_free=0).start(agent.server_id)
    from app.core.time_utils import cn_now
    _update(TaskInstance, rid, status=S.STOPPING, desired_state="stop", desired_state_at=cn_now())
    bg.join()
    assert bg.elapsed < 2 and [c["type"] for c in bg.result.json()["commands"]] == ["stop"]


def test_drain_with_want_commands_waits_for_commands(client, admin_token, agent_factory, queued_run, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 20)
    agent = agent_factory()
    rid = queued_run()
    _start(agent, rid)
    _update(__import__("app.models", fromlist=["Server"]).Server, agent.server_id, admin_state="draining")
    # 旧请求：排空立即返回
    t0 = time.monotonic()
    assert agent.claim(wait_s=5).json()["drain"] is True and time.monotonic() - t0 < 1
    # want_commands：排空不提前返回，停止时被唤醒
    bg = _BgClaim(agent, wait_s=25).start(agent.server_id)
    time.sleep(0.2)
    assert client.post(f"{API}/runs/{rid}/stop", headers=auth(admin_token)).status_code == 200
    bg.join()
    body = bg.result.json()
    assert body["drain"] is True and body["run"] is None and [c["type"] for c in body["commands"]] == ["stop"]
    assert bg.elapsed < 5


def test_distributed_stop_wakes_worker_servers(client, admin_token, agent_factory, coded_spider,
                                               no_legacy_dispatch, seed, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_CLAIM_POLL_INTERVAL_SECONDS", 20)
    _conn(client, admin_token, team_id=seed["team_a"])
    a = SeqAgent(agent_factory(slots_total=1))
    b = SeqAgent(agent_factory(slots_total=1))
    spider = coded_spider()
    run = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                    mode="distributed", worker_count=2).json()
    for ag in (a, b):
        spec = ag.claim_worker()
        assert ag.accept(spec).status_code == 200
        assert ag.event(run["id"], "started", {"pid": 7}, worker_id=spec["worker_id"]).status_code == 200
    bgs = [_BgClaim(ag.agent, wait_s=25, slots_free=0).start(ag.server_id) for ag in (a, b)]
    t0 = time.monotonic()
    assert client.post(f"{API}/runs/{run['id']}/stop", headers=auth(admin_token)).status_code == 200
    for bg in bgs:
        bg.join()
        cmds = bg.result.json()["commands"]
        assert len(cmds) == 1 and cmds[0]["type"] == "cluster" and cmds[0]["action"] == "shutdown"
    assert time.monotonic() - t0 < 3


def test_wake_marks_dropped_on_rollback():
    db = SessionLocal()
    try:
        db.query(TaskInstance.id).first()  # 开启事务（mark_run 本身就会查库）
        db.info[agent_wake._INFO_KEY] = {12345}
        db.rollback()
        assert agent_wake._INFO_KEY not in db.info
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Agent 客户端
# ---------------------------------------------------------------------------
class _FakeHttp:
    """按顺序返回预设响应；记录请求体。第 N 次 claim 之后让 Agent 停止。"""

    def __init__(self, agent, responses):
        self.agent = agent
        self.responses = list(responses)
        self.bodies = []

    def json(self, method, path, body=None, **kw):
        if path.endswith("/runs/claim"):
            self.bodies.append(body)
            if not self.responses:
                self.agent.stopping.set()
                return {"run": None, "redelivered": False, "drain": False, "commands": []}
            resp = self.responses.pop(0)
            if not self.responses:
                self.agent.stopping.set()
            return resp
        raise AssertionError(f"unexpected {method} {path}")


def _client_agent(tmp_path, slots=1):
    agent = agentmod.Agent(agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path),
                                                "--slots", str(slots)]))
    agent.setup_dirs()
    agent.need_hello = False
    return agent


def _running(agent, rid=11):
    d = agent.runs_dir / f"{rid}-1"
    d.mkdir(parents=True, exist_ok=True)
    run = agentmod.Run(agent, d, {"run_id": rid, "attempt": 1, "state": "running", "events_acked": 3,
                                  "spec": {"run_id": rid, "attempt": 1}})
    agent.runs[run.key] = run
    return run


def test_agent_claim_delivers_commands_once(tmp_path):
    agent = _client_agent(tmp_path, slots=1)
    run = _running(agent)
    stop = {"id": "stop:11:1:100", "type": "stop", "run_id": 11, "attempt": 1, "grace_s": 5}
    http = _FakeHttp(agent, [
        {"run": None, "redelivered": False, "drain": False, "commands": [stop]},
        {"run": None, "redelivered": False, "drain": False, "commands": [stop]},  # 未确认前重发同一 id
    ])
    agent.http = http
    agent.claim_loop()
    # 槽位已满 → 以 slots_free=0 收指令；请求带 want_commands，第二次带上已见过的 id
    assert http.bodies[0]["slots_free"] == 0 and http.bodies[0]["want_commands"] is True
    assert http.bodies[0]["seen_commands"] == []
    assert http.bodies[1]["seen_commands"] == [stop["id"]]
    assert [a for a, _ in run.controls] == ["stop"]  # 只执行一次
    assert agent.pending_acks == [stop["id"]]
    # 心跳里再收到同一指令也不重复执行
    agent.apply_control({"commands": [stop], "kill_runs": []})
    assert [a for a, _ in run.controls] == ["stop"] and agent.pending_acks == [stop["id"]]


def test_agent_old_control_plane_falls_back_to_heartbeat(tmp_path):
    agent = _client_agent(tmp_path, slots=1)
    _running(agent)
    http = _FakeHttp(agent, [{"run": None, "redelivered": False, "drain": False}])
    agent.http = http
    agent.claim_loop()
    assert agent.claim_commands is False and agent.can_listen_commands() is False


def test_agent_idle_without_runs_does_not_listen(tmp_path):
    agent = _client_agent(tmp_path, slots=0)
    assert agent.can_claim() is False and agent.can_listen_commands() is False
    _running(agent)
    assert agent.can_listen_commands() is True
    agent.upgrade_required = True
    assert agent.can_listen_commands() is False


# ===========================================================================
# 2. 分布式 worker 打散
# ===========================================================================
def _dist_run(client, admin_token, spider, n=2):
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="distributed", worker_count=n)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_spread_two_servers_each_take_one(client, admin_token, agent_factory, coded_spider,
                                          no_legacy_dispatch, seed, monkeypatch):
    monkeypatch.setattr(settings, "DISTRIBUTED_SPREAD_WAIT_SECONDS", 30)
    _conn(client, admin_token, team_id=seed["team_a"])
    a = SeqAgent(agent_factory(slots_total=4))
    b = SeqAgent(agent_factory(slots_total=4))
    run = _dist_run(client, admin_token, coded_spider())
    s0 = a.claim_worker()
    assert s0["run_id"] == run["id"] and a.accept(s0).status_code == 200
    # a 还有空槽，但该运行已有 worker 在 a 上：先让给其他服务器
    assert a.claim_worker() is None
    s1 = b.claim_worker()
    assert s1["run_id"] == run["id"] and s1["worker_id"] != s0["worker_id"]
    with SessionLocal() as db:
        ws = db.query(RunWorker).filter(RunWorker.run_id == run["id"]).all()
        assert {w.server_id for w in ws} == {a.server_id, b.server_id}


def test_spread_single_server_takes_rest_after_wait(client, admin_token, agent_factory, coded_spider,
                                                    no_legacy_dispatch, seed, monkeypatch):
    monkeypatch.setattr(settings, "DISTRIBUTED_SPREAD_WAIT_SECONDS", 30)
    _conn(client, admin_token, team_id=seed["team_a"])
    a = SeqAgent(agent_factory(slots_total=4))
    run = _dist_run(client, admin_token, coded_spider(), n=3)
    s0 = a.claim_worker()
    assert a.accept(s0).status_code == 200
    assert a.claim_worker() is None
    # 30 秒内没有其他服务器来领：把领取时间与排队时间往前拨 31 秒，模拟等待已过
    with SessionLocal() as db:
        w = db.query(RunWorker).filter(RunWorker.run_id == run["id"], RunWorker.server_id.isnot(None)).one()
        w.claimed_at = w.claimed_at - timedelta(seconds=31)
        r = db.get(TaskInstance, run["id"])
        r.queued_at = (r.queued_at or r.created_at) - timedelta(seconds=31)
        r.created_at = r.created_at - timedelta(seconds=31)
        db.commit()
    s1 = a.claim_worker()
    assert s1 is not None and s1["worker_id"] != s0["worker_id"] and a.accept(s1).status_code == 200
    # 刚领过一个：计时重新开始
    assert a.claim_worker() is None
    with SessionLocal() as db:
        for w in db.query(RunWorker).filter(RunWorker.run_id == run["id"], RunWorker.server_id.isnot(None)):
            w.claimed_at = w.claimed_at - timedelta(seconds=31)
        db.commit()
    s2 = a.claim_worker()
    assert s2 is not None and {s0["worker_id"], s1["worker_id"], s2["worker_id"]} == {"w0", "w1", "w2"}


def test_spread_disabled_with_zero(client, admin_token, agent_factory, coded_spider,
                                   no_legacy_dispatch, seed, monkeypatch):
    monkeypatch.setattr(settings, "DISTRIBUTED_SPREAD_WAIT_SECONDS", 0)
    _conn(client, admin_token, team_id=seed["team_a"])
    a = SeqAgent(agent_factory(slots_total=4))
    _dist_run(client, admin_token, coded_spider())
    s0 = a.claim_worker()
    assert a.accept(s0).status_code == 200
    s1 = a.claim_worker()
    assert s1 is not None and s1["worker_id"] != s0["worker_id"]


def test_spread_does_not_block_other_runs(client, admin_token, agent_factory, coded_spider,
                                          no_legacy_dispatch, seed, monkeypatch, queued_run):
    """被打散挡住的分布式运行不影响同一服务器领其他运行"""
    monkeypatch.setattr(settings, "DISTRIBUTED_SPREAD_WAIT_SECONDS", 30)
    _conn(client, admin_token, team_id=seed["team_a"])
    a = SeqAgent(agent_factory(slots_total=4))
    run1 = _dist_run(client, admin_token, coded_spider())
    s0 = a.claim_worker()
    assert s0["run_id"] == run1["id"] and a.accept(s0).status_code == 200
    run2 = _dist_run(client, admin_token, coded_spider())
    s = a.claim_worker()
    assert s is not None and s["run_id"] == run2["id"]

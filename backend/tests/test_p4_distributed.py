"""V3 P4 分布式运行：集群连接、创建校验、worker 领取、事件聚合、集群控制、死信接口、调度。"""
import json
import uuid

import pytest

from conftest import API, auth
from app.core.config import settings
from app.core.crypto import decrypt_text
from app.core.database import SessionLocal
from app.core.time_utils import cn_now
from app.models import (
    ClusterConnection, EventOutbox, RunEvent, RunWorker, Schedule, Server, TaskInstance, TaskStatus,
)
from app.services import agent_v1 as svc
from app.services import dead_letter_service as dl
from app.services.crawlo_command import argv_from_command

from test_agent_protocol_v1 import (  # noqa: F401
    Agent, _get, _update, agent_factory, enroll_token, make_server,
)
from test_runs_api_p2 import coded_spider, no_legacy_dispatch  # noqa: F401

S = TaskStatus
V1 = "/api/agent/v1"
REDIS_SECRET = "s3cret-pass"
REDIS_URL = f"redis://:s3cret-pass@10.0.0.5:6380/2"


@pytest.fixture(autouse=True)
def _no_spread(monkeypatch):
    """本文件的用例由一台服务器领完全部 worker，关掉打散（打散见 test_v30x.py）"""
    monkeypatch.setattr(settings, "DISTRIBUTED_SPREAD_WAIT_SECONDS", 0)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _conn(client, token, **body):
    payload = {"name": f"conn-{uuid.uuid4().hex[:6]}", "redis_url": REDIS_URL, **body}
    return client.post(f"{API}/cluster-connections", json=payload, headers=auth(token))


def _post_run(client, token, **body):
    return client.post(f"{API}/runs", json=body, headers=auth(token))


def _agent_event(agent, run_id, etype, data=None, attempt=1, worker_id="w0", seq=None, seqs=None):
    if seq is None:
        key = (run_id, attempt, worker_id)
        seqs = seqs if seqs is not None else {}
        seq = seqs.get(key, 0) + 1
        seqs[key] = seq
    body = {"attempt": attempt, "events": [{"seq": seq, "type": etype, "data": data or {}}]}
    if worker_id != "w0":
        body["worker_id"] = worker_id
    return agent.client.post(f"{V1}/runs/{run_id}/events", json=body, headers=agent.headers())


def _agent_log(agent, run_id, offset, data, attempt=1, worker_id="w0"):
    h = agent.headers()
    h["Content-Type"] = "application/octet-stream"
    url = f"{V1}/runs/{run_id}/logs?attempt={attempt}&offset={offset}"
    if worker_id != "w0":
        url += f"&worker_id={worker_id}"
    return agent.client.put(url, content=data, headers=h)


class SeqAgent:
    """包装契约测试的 Agent，按 (run, worker) 维护独立 seq 并支持 worker_id。"""

    def __init__(self, agent):
        self.agent = agent
        self.seqs = {}

    def __getattr__(self, name):
        return getattr(self.agent, name)

    def claim_worker(self, **kw):
        resp = self.agent.claim(**kw)
        assert resp.status_code == 200, resp.text
        return resp.json()["run"]

    def accept(self, spec, worker_id=None, seq=True):
        wid = worker_id or spec.get("worker_id") or "w0"
        if seq:
            return _agent_event(self.agent, spec["run_id"], "accepted", attempt=spec.get("attempt", 1),
                                worker_id=wid, seqs=self.seqs)
        body = {"attempt": spec.get("attempt", 1), "events": [{"seq": 1, "type": "accepted", "data": {}}]}
        if wid != "w0":
            body["worker_id"] = wid
        return self.agent.client.post(f"{V1}/runs/{spec['run_id']}/events", json=body,
                                      headers=self.agent.headers())

    def event(self, run_id, etype, data=None, attempt=1, worker_id="w0"):
        return _agent_event(self.agent, run_id, etype, data, attempt, worker_id, seqs=self.seqs)

    def log(self, run_id, offset, data, attempt=1, worker_id="w0"):
        return _agent_log(self.agent, run_id, offset, data, attempt, worker_id)


def _make_agent(agent_factory, **fields):
    return SeqAgent(agent_factory(**fields))


def _setup_running_run(client, admin_token, agent, spider, worker_count=2, **run_fields):
    body = {"spider_id": spider["id"], "target": {"any": True}, "mode": "distributed",
            "worker_count": worker_count, **run_fields}
    resp = _post_run(client, admin_token, **body)
    assert resp.status_code == 201, resp.text
    run = resp.json()
    specs = []
    for _ in range(worker_count):
        spec = agent.claim_worker()
        assert spec is not None and spec["run_id"] == run["id"]
        assert agent.accept(spec).status_code == 200
        assert agent.event(run["id"], "preparing", {"stage": "download"}).status_code == 200
        assert agent.event(run["id"], "started", {"pid": 100 + spec["worker_index"]},
                           worker_id=spec["worker_id"]).status_code == 200
        specs.append(spec)
    return run, specs


def _finish(agent, run_id, worker_id, exit_code=0, *, reason="finished", stats=None, **extra):
    data = {"exit_code": exit_code, "reason": reason, "stats": stats, **extra}
    return agent.event(run_id, "finished", data, worker_id=worker_id)


# ---------------------------------------------------------------------------
# 集群连接 CRUD / 权限 / 加密
# ---------------------------------------------------------------------------
def test_cluster_connection_crud_masked_and_encrypted(client, admin_token, user_token, seed, db_session):
    resp = _conn(client, user_token, team_id=seed["team_a"], description="team redis")
    assert resp.status_code == 201, resp.text
    conn = resp.json()
    assert conn["has_url"] is True and conn["host"] == "10.0.0.5" and conn["port"] == 6380
    assert "redis_url" not in conn and "password" not in json.dumps(conn).lower()
    assert REDIS_SECRET not in json.dumps(conn)
    row = db_session.get(ClusterConnection, conn["id"])
    assert row is not None and row.redis_url_enc != REDIS_URL and REDIS_SECRET not in row.redis_url_enc
    assert decrypt_text(row.redis_url_enc) == REDIS_URL

    # 列表只返回脱敏信息；团队 B 看不到
    listed = client.get(f"{API}/cluster-connections", headers=auth(user_token))
    assert listed.status_code == 200 and len(listed.json()) == 1
    assert REDIS_SECRET not in listed.text
    other = client.get(f"{API}/cluster-connections", headers=auth(_login_bob(client)))
    assert other.status_code == 200 and other.json() == []
    assert client.get(f"{API}/cluster-connections/{conn['id']}", headers=auth(_login_bob(client))).status_code == 404

    # 改名 / 改地址 / 停用
    patched = client.patch(f"{API}/cluster-connections/{conn['id']}",
                           json={"name": "renamed", "redis_url": "rediss://u:p2@redis.example.com:6380/1",
                                 "is_active": False, "description": "x"}, headers=auth(user_token))
    assert patched.status_code == 200, patched.text
    data = patched.json()
    assert data["name"] == "renamed" and data["is_active"] is False
    assert data["host"] == "redis.example.com" and data["port"] == 6380
    assert "p2" not in json.dumps(data)
    row = db_session.get(ClusterConnection, conn["id"])
    db_session.refresh(row)
    assert decrypt_text(row.redis_url_enc) == "rediss://u:p2@redis.example.com:6380/1"

    # 非法地址
    assert _conn(client, user_token, team_id=seed["team_a"], redis_url="http://x").status_code == 400
    assert _conn(client, user_token, team_id=seed["team_a"], redis_url="redis://").status_code == 400
    # 重名
    assert _conn(client, user_token, team_id=seed["team_a"], name="renamed").status_code == 400

    # 团队 B 不能改 / 删
    assert client.patch(f"{API}/cluster-connections/{conn['id']}", json={"name": "hack"},
                        headers=auth(_login_bob(client))).status_code == 404
    assert client.delete(f"{API}/cluster-connections/{conn['id']}",
                         headers=auth(_login_bob(client))).status_code == 404
    # 删除（未被引用）
    assert client.delete(f"{API}/cluster-connections/{conn['id']}", headers=auth(user_token)).status_code == 200
    db_session.expire_all()
    assert db_session.get(ClusterConnection, conn["id"]) is None


def _login_bob(client):
    resp = client.post(f"{API}/auth/login", data={"username": "bob", "password": "bob-pass-123"})
    assert resp.status_code == 200
    return resp.json()["access_token"]


def test_cluster_connection_platform_scope_admin_only(client, admin_token, user_token, seed, db_session):
    # 普通成员不能创建平台级连接（需要 platform:credentials）
    assert _conn(client, user_token, team_id=None).status_code == 403
    resp = _conn(client, admin_token, team_id=None, name="platform-redis")
    assert resp.status_code == 201, resp.text
    pid = resp.json()["id"]
    assert resp.json()["team_id"] is None
    # 普通成员列表不包含平台级，也取不到
    listed = client.get(f"{API}/cluster-connections", headers=auth(user_token))
    assert all(c["id"] != pid for c in listed.json())
    assert client.get(f"{API}/cluster-connections/{pid}", headers=auth(user_token)).status_code == 404
    assert client.patch(f"{API}/cluster-connections/{pid}", json={"name": "x"},
                        headers=auth(user_token)).status_code == 404
    assert client.delete(f"{API}/cluster-connections/{pid}", headers=auth(user_token)).status_code == 404
    # viewer 无 credential:write：看得见但 403
    from app.core.permissions import TeamRole
    from conftest import make_member  # noqa: F401
    # 权限校验见 test_cluster_connection_viewer_readonly


def test_cluster_connection_viewer_readonly(client, admin_token, user_token, seed, make_member, db_session):
    from app.core.permissions import TeamRole
    conn = _conn(client, user_token, team_id=seed["team_a"]).json()
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER)
    assert client.get(f"{API}/cluster-connections", headers=auth(viewer)).status_code == 200
    assert client.post(f"{API}/cluster-connections", json={"name": "v", "redis_url": REDIS_URL,
                                                           "team_id": seed["team_a"]},
                       headers=auth(viewer)).status_code == 403
    assert client.patch(f"{API}/cluster-connections/{conn['id']}", json={"name": "v"},
                        headers=auth(viewer)).status_code == 403
    assert client.delete(f"{API}/cluster-connections/{conn['id']}",
                         headers=auth(viewer)).status_code == 403


# ---------------------------------------------------------------------------
# 创建分布式运行
# ---------------------------------------------------------------------------
def test_create_distributed_run_fields_and_no_plaintext(client, admin_token, agent_factory, coded_spider,
                                                       seed, db_session, no_legacy_dispatch):
    conn = _conn(client, admin_token, team_id=seed["team_a"]).json()
    agent = _make_agent(agent_factory, slots_total=2)
    # hello 上报 slots_total=2
    spider = coded_spider()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     mode="distributed", worker_count=2, settings={"LOG_LEVEL": "DEBUG"})
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["distribution_mode"] == "distributed" and run["worker_count"] == 2
    assert run["cluster_connection_id"] == conn["id"]
    assert run["project_name"] == run["crawlo_project_name"]
    assert run["project_name"].replace("-", "").replace("_", "").isalnum()
    assert run["settings"]["PROJECT_NAME"] == run["project_name"]
    assert run["settings"]["REDIS_URL"] == f"cluster:{conn['id']}"
    assert run["settings"]["CRON_ENABLED"] is False
    assert run["settings"]["LOG_LEVEL"] == "DEBUG"
    assert REDIS_SECRET not in resp.text and "redis://" not in resp.text
    assert [(w["worker_id"], w["server_id"], w["status"]) for w in run["workers"]] == [
        ("w0", None, "pending"), ("w1", None, "pending")]

    db_run = db_session.get(TaskInstance, run["id"])
    assert db_run.distribution_mode == "distributed" and db_run.cluster_connection_id == conn["id"]
    assert db_run.project_name == run["project_name"] and db_run.worker_count == 2
    assert db_run.redis_namespace == f"{run['project_name']}:{spider['name']}"
    assert REDIS_SECRET not in json.dumps(db_run.settings)
    assert db_session.query(RunWorker).filter(RunWorker.run_id == db_run.id).count() == 2

    # 详情不返回 Redis 密码，只给脱敏连接信息
    detail = client.get(f"{API}/runs/{run['id']}", headers=auth(admin_token))
    assert detail.status_code == 200
    d = detail.json()
    assert d["degraded"] is False and d["distribution_mode"] == "distributed"
    assert d["cluster_connection"]["host"] == "10.0.0.5" and d["cluster_connection"]["port"] == 6380
    assert REDIS_SECRET not in detail.text and "redis_url" not in json.dumps(d["cluster_connection"])


def test_create_distributed_validation_and_capacity(client, admin_token, agent_factory, coded_spider,
                                                    seed, make_server, make_project, no_legacy_dispatch):
    conn = _conn(client, admin_token, team_id=seed["team_a"]).json()
    spider = coded_spider()
    # 没有目标 / 旧节点 / 非法模式 / worker_count 越界
    assert _post_run(client, admin_token, spider_id=spider["id"], mode="distributed",
                     worker_count=1).status_code == 422
    node_id = 999
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"node_id": node_id},
                     mode="distributed", worker_count=1)
    assert resp.status_code in (400, 404)
    assert _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="bogus", worker_count=1).status_code == 422
    assert _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="distributed", worker_count=0).status_code == 422
    # 无可用槽位：单服务器 1 槽，要 2 个 worker
    one = agent_factory(slots_total=1)
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": one.server_id},
                     mode="distributed", worker_count=2)
    assert resp.status_code == 409 and "槽位" in resp.json()["detail"]
    # 两台各 1 槽按标签合计 2：通过
    a = agent_factory(slots_total=1, labels={"pool": "p"})
    b = agent_factory(slots_total=1, labels={"pool": "p"})
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"labels": {"pool": "p"}},
                     mode="distributed", worker_count=2)
    assert resp.status_code == 201, resp.text
    assert _post_run(client, admin_token, spider_id=spider["id"], target={"labels": {"pool": "p"}},
                     mode="distributed", worker_count=3).status_code == 409
    # 非法 project_name
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": a.server_id},
                     mode="distributed", worker_count=1, project_name="bad name!")
    assert resp.status_code == 422
    # 团队未配置连接（团队 B）
    bob = _login_bob(client)
    p_b = make_project(token=admin_token, team_id=seed["team_b"])
    sp_b = coded_spider(project_id=p_b["id"], token=admin_token)
    resp = _post_run(client, bob, spider_id=sp_b["id"], target={"any": True}, mode="distributed", worker_count=1)
    assert resp.status_code == 400 and "集群连接" in resp.json()["detail"]


def test_create_distributed_team_vs_platform_connection(client, admin_token, user_token, coded_spider,
                                                        make_server, seed, no_legacy_dispatch):
    team_conn = _conn(client, user_token, team_id=seed["team_a"], name="team").json()
    platform_conn = _conn(client, admin_token, team_id=None, name="platform").json()
    s = make_server(team_id=seed["team_a"], slots_total=4)
    spider = coded_spider(token=user_token)
    # 默认取团队级连接
    resp = _post_run(client, user_token, spider_id=spider["id"], target={"server_id": s},
                     mode="distributed", worker_count=1)
    assert resp.status_code == 201, resp.text
    assert resp.json()["cluster_connection_id"] == team_conn["id"]
    # 普通成员不能指定平台级连接
    resp = _post_run(client, user_token, spider_id=spider["id"], target={"server_id": s},
                     mode="distributed", worker_count=1, cluster_connection_id=platform_conn["id"])
    assert resp.status_code == 403
    # 管理员可以显式指定平台级连接
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": s},
                     mode="distributed", worker_count=1, cluster_connection_id=platform_conn["id"])
    assert resp.status_code == 201 and resp.json()["cluster_connection_id"] == platform_conn["id"]
    # 团队级连接与团队不匹配 / 不存在
    assert _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": s},
                     mode="distributed", worker_count=1, cluster_connection_id=999999).status_code == 404


# ---------------------------------------------------------------------------
# 领取、spec、argv、日志 / 事件按 worker
# ---------------------------------------------------------------------------
def test_distributed_claim_spec_and_argv(client, admin_token, agent_factory, coded_spider, seed,
                                         db_session, no_legacy_dispatch):
    conn = _conn(client, admin_token, team_id=seed["team_a"]).json()
    agent = _make_agent(agent_factory, slots_total=2)
    spider = coded_spider()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     mode="distributed", worker_count=2, settings={"LOG_LEVEL": "INFO"})
    assert resp.status_code == 201, resp.text
    run = resp.json()

    spec0 = agent.claim_worker()
    assert spec0["run_id"] == run["id"] and spec0["worker_id"] == "w0" and spec0["worker_index"] == 0
    assert spec0["mode"] == "distributed"
    cmd = spec0["command"]
    assert cmd["kind"] == "crawlo" and cmd["mode"] == "distributed" and cmd["fresh"] is True
    assert cmd["settings"]["PROJECT_NAME"] == run["project_name"]
    assert cmd["settings"]["REDIS_URL"] == REDIS_URL
    assert cmd["settings"]["CRON_ENABLED"] == "False"
    assert cmd["settings"]["STATS_RECORD_DIR"] == "${RUN_DIR}/stats"
    assert cmd["settings"]["LOG_LEVEL"] == "INFO"
    assert spec0["cluster"] == {"project_name": run["project_name"], "spider": spider["name"],
                                "redis_url": REDIS_URL}
    assert "QUEUE_SERIALIZATION_COMPAT" not in cmd["settings"]
    argv = argv_from_command(cmd, "/venv/bin/python", "/data/runs/1-1-w0")
    assert argv[:5] == ["/venv/bin/python", "-m", "crawlo.cli", "run", spider["name"]]
    assert argv[5:7] == ["--mode", "distributed"] and "--fresh" in argv
    joined = " ".join(argv)
    assert f"-s PROJECT_NAME={run['project_name']}" in joined
    assert f"-s REDIS_URL={REDIS_URL}" in joined
    assert "-s CRON_ENABLED=False" in joined
    # 密码绝不出现在运行记录 / 详情接口
    detail = client.get(f"{API}/runs/{run['id']}", headers=auth(admin_token))
    assert REDIS_SECRET not in detail.text
    db_run = db_session.get(TaskInstance, run["id"])
    assert REDIS_SECRET not in json.dumps(db_run.settings)

    assert agent.accept(spec0).status_code == 200
    spec1 = agent.claim_worker()
    assert spec1["worker_id"] == "w1" and spec1["worker_index"] == 1
    assert "--mode" not in spec1["command"]["args"]
    # 容量已满
    assert agent.accept(spec1).status_code == 200
    assert agent.claim_worker() is None

    # 每个 worker 独立事件 seq / 日志
    assert agent.event(run["id"], "started", {"pid": 1}, worker_id="w0").status_code == 200
    assert agent.event(run["id"], "started", {"pid": 2}, worker_id="w1").status_code == 200
    assert agent.log(run["id"], 0, b"w0-log\n", worker_id="w0").status_code == 200
    assert agent.log(run["id"], 0, b"w1-log\n", worker_id="w1").status_code == 200
    from app.services.log_store import get_log_store
    store = get_log_store()
    created = _get(TaskInstance, run["id"]).created_at
    assert store.read(run["id"], "w0", 0, 1000, created_at=created) == b"w0-log\n"
    assert store.read(run["id"], "w1", 0, 1000, created_at=created) == b"w1-log\n"
    # 事件按 (run, attempt, worker, seq) 去重：w0 的 seq 1 与 w1 的 seq 1 互不冲突
    with SessionLocal() as db:
        count = db.query(RunEvent).filter(RunEvent.run_id == run["id"], RunEvent.seq == 1).count()
        assert count >= 2
    # 不属于本服务器 worker 的日志 / 事件被拒绝
    other = _make_agent(agent_factory, slots_total=1)
    h = other.headers()
    r = other.client.put(f"{V1}/runs/{run['id']}/logs?attempt=1&offset=100&worker_id=w0", content=b"x", headers=h)
    assert r.status_code == 409


def test_distributed_claim_across_servers_and_redelivery(client, admin_token, agent_factory, coded_spider,
                                                         no_legacy_dispatch, seed):
    _conn(client, admin_token, team_id=seed["team_a"])
    a = _make_agent(agent_factory, slots_total=1)
    b = _make_agent(agent_factory, slots_total=1)
    spider = coded_spider()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="distributed", worker_count=2)
    assert resp.status_code == 201, resp.text
    run = resp.json()
    spec = a.claim_worker()
    assert spec["run_id"] == run["id"]
    # 未确认前再次领取：重发同一个 worker（不额外占槽）
    again = a.claim_worker()
    assert again["worker_id"] == spec["worker_id"]
    # 不带 holding 的响应丢失重发没有 redelivered 信息？直接调用返回 redelivered=True
    r = a.client.post(f"{V1}/runs/claim", json={"wait_s": 0, "holding": []}, headers=a.headers())
    assert r.json()["redelivered"] is True and r.json()["run"]["worker_id"] == spec["worker_id"]
    assert a.accept(spec).status_code == 200
    # 另一台服务器领取另一个 worker
    spec_b = b.claim_worker()
    assert spec_b["run_id"] == run["id"] and spec_b["worker_id"] != spec["worker_id"]
    assert b.accept(spec_b).status_code == 200
    with SessionLocal() as db:
        ws = db.query(RunWorker).filter(RunWorker.run_id == run["id"]).order_by(RunWorker.worker_id).all()
        assert {w.worker_id for w in ws} == {"w0", "w1"}
        assert {w.server_id for w in ws} == {a.server_id, b.server_id}
        db_run = db.get(TaskInstance, run["id"])
        assert db_run.claimed_at is not None
        assert a.claim_worker() is None and b.claim_worker() is None


def test_distributed_connection_disabled_fails_env_error(client, admin_token, agent_factory, coded_spider,
                                                         seed, db_session, no_legacy_dispatch):
    conn = _conn(client, admin_token, team_id=seed["team_a"]).json()
    agent = _make_agent(agent_factory, slots_total=1)
    spider = coded_spider()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     mode="distributed", worker_count=1)
    assert resp.status_code == 201
    row = db_session.get(ClusterConnection, conn["id"])
    row.is_active = False
    db_session.commit()
    assert agent.claim_worker() is None
    run = _get(TaskInstance, resp.json()["id"])
    assert run.status == S.FAILED and run.failure_class == "env_error"
    w = db_session.query(RunWorker).filter(RunWorker.run_id == run.id).first()
    db_session.refresh(w)
    assert w.status == "failed" and w.failure_class == "env_error"


# ---------------------------------------------------------------------------
# 状态聚合：成功 / 降级 / 失败 / 超时 / 丢失 / 停止 / 暂停恢复
# ---------------------------------------------------------------------------
def test_distributed_aggregation_success_and_degraded(client, admin_token, agent_factory, coded_spider,
                                                      no_legacy_dispatch, seed):
    _conn(client, admin_token, team_id=seed["team_a"])
    agent = _make_agent(agent_factory, slots_total=2)
    spider = coded_spider()
    run, specs = _setup_running_run(client, admin_token, agent, spider, worker_count=2,
                                    settings={"LOG_LEVEL": "DEBUG"})
    assert _get(TaskInstance, run["id"]).status == S.RUNNING
    # 两个 worker 都成功：统计求和
    s0 = {"spider": spider["name"], "timestamp": 1, "stats": {"response_received_count": 10,
                                                             "item_successful_count": 3, "crawlo:log_count/ERROR": 1}}
    s1 = {"spider": spider["name"], "timestamp": 2, "stats": {"response_received_count": 5,
                                                             "item_successful_count": 2, "log_count/ERROR": 0}}
    assert _finish(agent, run["id"], "w0", 0, stats=s0).status_code == 200
    # 一个 worker 结束但另一个还在跑：run 仍 RUNNING
    assert _get(TaskInstance, run["id"]).status == S.RUNNING
    assert _finish(agent, run["id"], "w1", 0, stats=s1).status_code == 200
    db_run = _get(TaskInstance, run["id"])
    assert db_run.status == S.SUCCESS and db_run.exit_code == 0
    assert db_run.responses == 15 and db_run.items == 5 and db_run.errors == 1
    assert db_run.stats["degraded"] is False and db_run.stats["worker_count"] == 2
    assert db_run.stats["response_received_count"] == 15
    detail = client.get(f"{API}/runs/{run['id']}", headers=auth(admin_token)).json()
    assert detail["degraded"] is False
    assert all(w["status"] == "success" for w in detail["workers"])

    # 部分失败 → SUCCESS + degraded
    run2, specs2 = _setup_running_run(client, admin_token, agent, spider, worker_count=2)
    assert _finish(agent, run2["id"], "w0", 0, stats=s1).status_code == 200
    resp = _finish(agent, run2["id"], "w1", 1, reason="error", error_message="boom").status_code
    assert resp == 200
    db2 = _get(TaskInstance, run2["id"])
    assert db2.status == S.SUCCESS and db2.stats["degraded"] is True
    assert db2.stats["failed_workers"] == ["w1"] and db2.failure_class is None
    detail2 = client.get(f"{API}/runs/{run2['id']}", headers=auth(admin_token)).json()
    assert detail2["degraded"] is True
    assert {w["worker_id"]: w["status"] for w in detail2["workers"]} == {"w0": "success", "w1": "failed"}

    # 全部失败 → FAILED（继承失败类）
    run3, _ = _setup_running_run(client, admin_token, agent, spider, worker_count=2)
    assert _finish(agent, run3["id"], "w0", 1, reason="error", error_message="bad0").status_code == 200
    assert _finish(agent, run3["id"], "w1", 2, reason="error", error_message="bad1").status_code == 200
    db3 = _get(TaskInstance, run3["id"])
    assert db3.status == S.FAILED and db3.failure_class == "exit_code"
    assert "bad0" in (db3.error_message or "") or "bad1" in (db3.error_message or "")

    # 全部超时 → TIMEOUT
    run4, _ = _setup_running_run(client, admin_token, agent, spider, worker_count=2)
    assert _finish(agent, run4["id"], "w0", -15, timed_out=True, reason="timeout").status_code == 200
    assert _finish(agent, run4["id"], "w1", -15, timed_out=True, reason="timeout").status_code == 200
    db4 = _get(TaskInstance, run4["id"])
    assert db4.status == S.TIMEOUT and db4.failure_class == "timeout"


def test_distributed_pause_resume_and_stop_commands(client, admin_token, agent_factory, coded_spider,
                                                    no_legacy_dispatch, seed):
    _conn(client, admin_token, team_id=seed["team_a"])
    agent = _make_agent(agent_factory, slots_total=2)
    spider = coded_spider()
    run, specs = _setup_running_run(client, admin_token, agent, spider, worker_count=2)
    rid = run["id"]

    # 暂停：desired_state=pause → cluster pause 指令；Agent 确认后发 paused 事件 → run PAUSED
    p = client.post(f"{API}/execution/tasks/{rid}/pause", headers=auth(admin_token))
    assert p.status_code == 200, p.text
    cmd = svc.pending_commands(SessionLocal(), agent.server_id)
    pause_cmds = [c for c in cmd if c["run_id"] == rid]
    assert len(pause_cmds) == 1
    c = pause_cmds[0]
    assert c["type"] == "cluster" and c["action"] == "pause"
    assert c["worker_id"] in ("w0", "w1") and c["id"].endswith(c["worker_id"])
    reports = [{"run_id": rid, "attempt": 1, "worker_id": w, "state": "running"} for w in ("w0", "w1")]
    assert agent.heartbeat(acks=[c["id"]], runs=reports).status_code == 200
    with SessionLocal() as db:
        assert svc.pending_commands(db, agent.server_id) == [] or \
               all(x["run_id"] != rid for x in svc.pending_commands(db, agent.server_id))
    assert agent.event(rid, "paused", worker_id=c["worker_id"]).status_code == 200
    assert _get(TaskInstance, rid).status == S.PAUSED
    # paused 事件后不再下发 resume（desired_state 仍为 pause）
    with SessionLocal() as db:
        assert all(x["run_id"] != rid for x in svc.pending_commands(db, agent.server_id))

    # 恢复：desired_state=run → cluster resume → resumed 事件 → RUNNING
    r = client.post(f"{API}/execution/tasks/{rid}/resume", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    with SessionLocal() as db:
        cmds = [x for x in svc.pending_commands(db, agent.server_id) if x["run_id"] == rid]
    assert len(cmds) == 1 and cmds[0]["type"] == "cluster" and cmds[0]["action"] == "resume"
    assert agent.heartbeat(acks=[cmds[0]["id"]], runs=reports).status_code == 200
    assert agent.event(rid, "resumed", worker_id=cmds[0]["worker_id"]).status_code == 200
    assert _get(TaskInstance, rid).status == S.RUNNING

    # 停止：STOPPING → cluster shutdown 指令；所有 worker stopped 退出 → CANCELLED
    s = client.post(f"{API}/execution/tasks/{rid}/stop", headers=auth(admin_token))
    assert s.status_code == 200, s.text
    assert _get(TaskInstance, rid).status == S.STOPPING
    with SessionLocal() as db:
        cmds = [x for x in svc.pending_commands(db, agent.server_id) if x["run_id"] == rid]
    assert len(cmds) == 1 and cmds[0]["type"] == "cluster" and cmds[0]["action"] == "shutdown"
    assert agent.heartbeat(acks=[cmds[0]["id"]], runs=reports).status_code == 200
    assert _finish(agent, rid, "w0", 0, stopped=True).status_code == 200
    assert _get(TaskInstance, rid).status == S.STOPPING
    assert _finish(agent, rid, "w1", -15, stopped=True).status_code == 200
    db_run = _get(TaskInstance, rid)
    assert db_run.status == S.CANCELLED and db_run.finish_reason == "stopped"


def test_distributed_reconcile_lost_worker_and_degraded(client, admin_token, agent_factory, coded_spider,
                                                        seed, monkeypatch):
    _conn(client, admin_token, team_id=seed["team_a"])
    agent = _make_agent(agent_factory, slots_total=3)
    spider = coded_spider()
    # 单 worker 丢失 → run LOST
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="distributed", worker_count=1)
    rid = resp.json()["id"]
    spec = agent.claim_worker()
    assert agent.accept(spec).status_code == 200
    assert agent.event(rid, "started", {"pid": 7}, worker_id="w0").status_code == 200
    # 连续两次心跳不上报该 worker → LOST
    assert agent.heartbeat(runs=[]).status_code == 200
    assert _get(TaskInstance, rid).status == S.RUNNING
    assert agent.heartbeat(runs=[]).status_code == 200
    db_run = _get(TaskInstance, rid)
    assert db_run.status == S.LOST and db_run.failure_class == "agent_missing"
    w = SessionLocal().query(RunWorker).filter(RunWorker.run_id == rid).first()
    assert w.status == "lost" and w.failure_class == "agent_missing"

    # 两 worker：w1 丢失，w0 继续并成功 → degraded success
    monkeypatch.setattr(settings, "AGENT_MISSING_REPORTS_TO_LOST", 2)
    resp2 = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                      mode="distributed", worker_count=2)
    rid2 = resp2.json()["id"]
    s0 = agent.claim_worker()
    agent.accept(s0)
    agent.event(rid2, "started", {"pid": 8}, worker_id=s0["worker_id"])
    s1 = agent.claim_worker()
    agent.accept(s1)
    agent.event(rid2, "started", {"pid": 9}, worker_id=s1["worker_id"])
    # 只上报 w0 两次 → w1 丢失
    report0 = [{"run_id": rid2, "attempt": 1, "worker_id": s0["worker_id"], "state": "running"}]
    assert agent.heartbeat(runs=report0).status_code == 200
    assert agent.heartbeat(runs=report0).status_code == 200
    db2 = _get(TaskInstance, rid2)
    assert db2.status == S.RUNNING
    assert _finish(agent, rid2, s0["worker_id"], 0).status_code == 200
    db2 = _get(TaskInstance, rid2)
    assert db2.status == S.SUCCESS and db2.stats["degraded"] is True
    assert db2.stats["failed_workers"] == [s1["worker_id"]]


def test_distributed_server_lost_reaper(client, admin_token, agent_factory, coded_spider, seed, db_session):
    from datetime import timedelta
    from app.services import agent_v1

    _conn(client, admin_token, team_id=seed["team_a"])
    a = _make_agent(agent_factory, slots_total=1)
    b = _make_agent(agent_factory, slots_total=1)
    spider = coded_spider()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="distributed", worker_count=2)
    rid = resp.json()["id"]
    sa = a.claim_worker()
    a.accept(sa)
    a.event(rid, "started", {"pid": 1}, worker_id=sa["worker_id"])
    sb = b.claim_worker()
    b.accept(sb)
    b.event(rid, "started", {"pid": 2}, worker_id=sb["worker_id"])
    # 让服务器 A 失联超过宽限期
    srv_a = db_session.get(Server, a.server_id)
    srv_a.agent_state = "online"
    srv_a.last_heartbeat_at = cn_now() - timedelta(seconds=4000)
    db_session.commit()
    out = agent_v1.reap_servers(db_session)
    assert a.server_id in out["server_offline"]
    # 只有 w0 丢失，run 仍在运行（w1 还在）
    db_run = _get(TaskInstance, rid)
    assert db_run.status == S.RUNNING
    assert _finish(b, rid, sb["worker_id"], 0).status_code == 200
    db_run = _get(TaskInstance, rid)
    assert db_run.status == S.SUCCESS and db_run.stats["degraded"] is True


def test_distributed_schedule_mode_and_retry(client, admin_token, agent_factory, coded_spider, seed,
                                             no_legacy_dispatch):
    _conn(client, admin_token, team_id=seed["team_a"])
    agent = _make_agent(agent_factory, slots_total=2)
    spider = coded_spider()
    resp = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 3600,
        "target": {"any": True}, "mode": "distributed", "worker_count": 2, "enabled": False,
    }, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    sched = resp.json()
    assert sched["mode"] == "distributed" and sched["worker_count"] == 2
    resp = client.post(f"{API}/schedules/{sched['id']}/run-now", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["task_id"]
    run = _get(TaskInstance, run_id)
    assert run.distribution_mode == "distributed" and run.worker_count == 2
    ws = SessionLocal().query(RunWorker).filter(RunWorker.run_id == run_id).all()
    assert len(ws) == 2
    # 状态更新为失败的分布式运行 -> 手动重试沿用分布式配置
    _update(TaskInstance, run_id, status=S.FAILED)
    retry = client.post(f"{API}/execution/tasks/{run_id}/retry", headers=auth(admin_token))
    assert retry.status_code == 200, retry.text
    new = _get(TaskInstance, retry.json()["task_id"])
    assert new.distribution_mode == "distributed" and new.worker_count == 2
    assert new.cluster_connection_id == run.cluster_connection_id and new.project_name == run.project_name
    assert new.settings["REDIS_URL"].startswith("cluster:")
    # 修改调度模式为 standalone 自动归一 worker_count=1
    upd = client.put(f"{API}/schedules/{sched['id']}",
                     json={"mode": "standalone", "worker_count": 5}, headers=auth(admin_token))
    assert upd.status_code == 200 and upd.json()["mode"] == "standalone" and upd.json()["worker_count"] == 1
    bad = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 3600,
        "target": {"any": True}, "mode": "bad"}, headers=auth(admin_token))
    assert bad.status_code == 400


# ---------------------------------------------------------------------------
# 死信服务与接口
# ---------------------------------------------------------------------------
class FakeRedis:
    """最小内存 Redis（只覆盖死信模块用到的 Stream / SCAN 操作），记录调用以断言与 CLI 一致。"""

    def __init__(self):
        self.streams = {}
        self.calls = []
        self._seq = 0

    def _next_id(self):
        self._seq += 1
        return f"{self._seq}-0".encode()

    def xlen(self, key):
        self.calls.append(("xlen", key))
        return len(self.streams.get(key, []))

    def xadd(self, key, fields, maxlen=None, approximate=False):
        self.calls.append(("xadd", key, dict(fields), maxlen, approximate))
        mid = self._next_id()
        self.streams.setdefault(key, []).append((mid, dict(fields)))
        return mid

    def xdel(self, key, *ids):
        self.calls.append(("xdel", key, ids))
        idset = set(ids)
        before = len(self.streams.get(key, []))
        self.streams[key] = [(m, f) for m, f in self.streams.get(key, []) if m not in idset]
        return before - len(self.streams[key])

    def xrevrange(self, key, max="+", min="-", count=None):
        self.calls.append(("xrevrange", key, max, min, count))
        rows = list(reversed(self.streams.get(key, [])))
        return rows[:count] if count else rows

    def xrange(self, key, min="-", max="+", count=None):
        self.calls.append(("xrange", key, min, max, count))
        def _txt(v):
            return v.decode() if isinstance(v, (bytes, bytearray)) else str(v)
        lo, hi = _txt(min), _txt(max)
        rows = []
        for m, f in self.streams.get(key, []):
            ms = _txt(m)
            if lo != "-" and ms < lo:
                continue
            if hi != "+" and ms > hi:
                continue
            rows.append((m, f))
        rows.sort(key=lambda x: _txt(x[0]))
        return rows[:count] if count else rows

    def xpending(self, key, group=None):
        self.calls.append(("xpending", key, group))
        return {"pending": 0}

    def scan_iter(self, match=None, count=None):
        import fnmatch
        self.calls.append(("scan_iter", match))
        for k in list(self.streams.keys()):
            ks = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
            if match is None or fnmatch.fnmatch(ks, match):
                yield k

    def close(self):
        self.calls.append(("close",))


def _seed_dead(fake, project, spider, n=3):
    dead = dl.keys_for(project, spider)["dead"]
    for i in range(n):
        fields = {
            b"data": json.dumps({"url": f"https://example.com/{i}", "meta": {"x": 1}}).encode(),
            b"retry_count": str(3).encode(),
            b"dead_reason": b"max_retries",
            b"dead_at": str(1765760400 + i).encode(),
            b"original_message_id": f"{i}-0".encode(),
            b"method": b"GET",
        }
        fake.streams.setdefault(dead, []).append((f"{i + 1}-0".encode(), fields))


def test_dead_letter_service_operations():
    fake = FakeRedis()
    _seed_dead(fake, "proj", "sp", 3)
    keys = dl.keys_for("proj", "sp")
    # 另一个爬虫与一个无死信的流
    fake.streams[dl.keys_for("proj", "other")["dead"]] = [(b"9-0", {b"data": b'{"url":"u2"}', b"retry_count": b"1"})]
    fake.streams[dl.keys_for("proj", "sp")["tasks"]] = [(b"5-0", {b"data": b"{}"})]

    streams = dl.list_streams(fake, project="proj")
    by_spider = {(s["project"], s["spider"]): s for s in streams["items"]}
    assert by_spider[("proj", "sp")]["dead_count"] == 3
    assert by_spider[("proj", "sp")]["task_count"] == 1
    assert by_spider[("proj", "other")]["dead_count"] == 1
    assert streams["total_dead"] == 4
    all_streams = dl.list_streams(fake)
    assert {s["spider"] for s in all_streams["items"]} == {"sp", "other"}
    only = dl.list_streams(fake, project="proj", spider="sp")
    assert len(only["items"]) == 1

    page = dl.list_messages(fake, "proj", "sp", skip=1, limit=1)
    assert page["total"] == 3 and len(page["items"]) == 1
    msg = page["items"][0]
    assert msg["id"] == "2-0"  # 新→旧：3,2,1
    assert msg["url"] == "https://example.com/1"
    assert msg["retry_count"] == 3 and msg["error"] == "max_retries"
    assert msg["time"].startswith("2025-12-") and msg["original_message_id"] == "1-0"

    # 重投指定消息：与 crawlo dead-letter retry 相同（XADD tasks, maxlen=100000, approximate=True,
    # retry_count=0, 去除死信元数据；随后 XDEL）
    fake.calls.clear()
    res = dl.retry_messages(fake, "proj", "sp", ids=["1-0"])
    assert res["moved"] == 1 and res["moved_ids"] == ["1-0"] and res["remaining"] == 2
    xadd_calls = [c for c in fake.calls if c[0] == "xadd"]
    assert len(xadd_calls) == 1
    op, key, fields, maxlen, approx = xadd_calls[0]
    assert key == dl.keys_for("proj", "sp")["tasks"]
    assert maxlen == 100000 and approx is True
    assert fields[b"retry_count"] == b"0"
    for dropped in (b"dead_at", b"dead_reason", b"original_message_id"):
        assert dropped not in fields
    assert fields[b"data"] == json.dumps({"url": "https://example.com/0", "meta": {"x": 1}}).encode()
    assert fake.streams[dl.keys_for("proj", "sp")["tasks"]][-1][1] == fields
    assert any(c[0] == "xdel" and c[1] == keys["dead"] for c in fake.calls)
    # 剩余消息按最多 limit 重投
    res2 = dl.retry_messages(fake, "proj", "sp", limit=1)
    assert res2["moved"] == 1 and res2["remaining"] == 1

    # 丢弃
    res3 = dl.discard_messages(fake, "proj", "sp", ids=["2-0"])
    assert res3["deleted"] == 1 and res3["remaining"] == 0


def test_dead_letter_api_permissions_audit_and_redis(monkeypatch, client, admin_token, user_token, seed,
                                                     make_member, db_session):
    conn = _conn(client, user_token, team_id=seed["team_a"]).json()
    fake = FakeRedis()
    _seed_dead(fake, "proj", "sp", 2)
    monkeypatch.setattr(dl, "make_redis_client", lambda url, **kw: fake)

    # 读：团队 A 可看；团队 B 不可见（404）
    bob = _login_bob(client)
    for params in ({"cluster_connection_id": conn["id"], "project": "proj"},
                   {"cluster_connection_id": conn["id"], "project": "proj", "spider": "sp"}):
        url = f"{API}/dead-letter/streams" if "project" in params and "spider" not in params \
            else f"{API}/dead-letter/streams"
        r = client.get(f"{API}/dead-letter/streams", params=params, headers=auth(user_token))
        assert r.status_code == 200, r.text
    assert client.get(f"{API}/dead-letter/streams", params={"cluster_connection_id": conn["id"]},
                      headers=auth(bob)).status_code == 404
    r = client.get(f"{API}/dead-letter/messages", params={
        "cluster_connection_id": conn["id"], "project": "proj", "spider": "sp", "skip": 0, "limit": 10},
        headers=auth(user_token))
    assert r.status_code == 200 and r.json()["total"] == 2
    assert r.json()["items"][0]["url"].startswith("https://example.com/")
    assert client.get(f"{API}/dead-letter/messages", params={
        "cluster_connection_id": conn["id"], "project": "proj", "spider": "sp"},
        headers=auth(bob)).status_code == 404

    # 重试需要 task:run：viewer 403；团队 A maintainer 可重试
    _, viewer = make_member(seed["team_a"], __import__("app.core.permissions", fromlist=["TeamRole"]).TeamRole.VIEWER)
    assert client.post(f"{API}/dead-letter/retry", json={
        "cluster_connection_id": conn["id"], "project": "proj", "spider": "sp", "ids": ["1-0"]},
        headers=auth(viewer)).status_code == 403
    r = client.post(f"{API}/dead-letter/retry", json={
        "cluster_connection_id": conn["id"], "project": "proj", "spider": "sp", "ids": ["1-0"]},
        headers=auth(user_token))
    assert r.status_code == 200, r.text
    assert r.json()["moved"] == 1 and r.json()["remaining"] == 1
    # 丢弃需要 task:delete：maintainer(team A) 有 task:delete
    r = client.request("DELETE", f"{API}/dead-letter/messages", json={
        "cluster_connection_id": conn["id"], "project": "proj", "spider": "sp", "ids": ["2-0"]},
        headers=auth(user_token))
    assert r.status_code == 200 and r.json()["deleted"] == 1
    # 审计动作记录
    from app.models import AuditLog
    actions = {a.action for a in db_session.query(AuditLog).filter(
        AuditLog.action.in_(["dead_letter.retry", "dead_letter.discard"])).all()}
    assert {"dead_letter.retry", "dead_letter.discard"} <= actions
    # 平台级连接仅管理员
    pconn = _conn(client, admin_token, team_id=None, name="plat").json()
    assert client.get(f"{API}/dead-letter/streams", params={"cluster_connection_id": pconn["id"]},
                      headers=auth(user_token)).status_code == 404
    assert client.get(f"{API}/dead-letter/streams", params={"cluster_connection_id": pconn["id"]},
                      headers=auth(admin_token)).status_code == 200
    # 停用连接 -> 409
    client.patch(f"{API}/cluster-connections/{conn['id']}", json={"is_active": False},
                 headers=auth(user_token))
    r = client.get(f"{API}/dead-letter/streams", params={"cluster_connection_id": conn["id"]},
                   headers=auth(user_token))
    assert r.status_code == 409


def test_dead_letter_api_redis_error_sanitized(monkeypatch, client, user_token, seed, db_session):
    conn = _conn(client, user_token, team_id=seed["team_a"]).json()

    class Boom:
        def __init__(self):
            pass

        def __getattr__(self, name):
            def fn(*a, **k):
                raise OSError("connection refused")
            return fn

        def close(self):
            pass

    monkeypatch.setattr(dl, "make_redis_client", lambda url, **kw: Boom())
    r = client.get(f"{API}/dead-letter/streams", params={"cluster_connection_id": conn["id"]},
                   headers=auth(user_token))
    assert r.status_code == 502
    assert REDIS_SECRET not in r.text

def test_distributed_serialization_compat_and_stop_with_unclaimed_worker(client, admin_token, agent_factory,
                                                                         coded_spider, seed, monkeypatch,
                                                                         no_legacy_dispatch):
    monkeypatch.setattr(settings, "DISTRIBUTED_SERIALIZATION_COMPAT", "v1")
    _conn(client, admin_token, team_id=seed["team_a"])
    agent = _make_agent(agent_factory, slots_total=2)
    spider = coded_spider()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"any": True},
                     mode="distributed", worker_count=2)
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["settings"]["QUEUE_SERIALIZATION_COMPAT"] == "v1"
    spec = agent.claim_worker()
    assert spec["command"]["settings"]["QUEUE_SERIALIZATION_COMPAT"] == "v1"
    assert agent.accept(spec).status_code == 200
    assert agent.event(run["id"], "started", {"pid": 55}, worker_id=spec["worker_id"]).status_code == 200
    # 只领取了一个 worker：停止时未领取的 worker 直接取消，已启动的 worker 报 stopped 后 run CANCELLED
    s = client.post(f"{API}/execution/tasks/{run['id']}/stop", headers=auth(admin_token))
    assert s.status_code == 200, s.text
    assert _get(TaskInstance, run["id"]).status == S.STOPPING
    with SessionLocal() as db:
        ws = {w.worker_id: w.status for w in db.query(RunWorker).filter(RunWorker.run_id == run["id"]).all()}
    assert ws[spec["worker_id"]] in ("running", "preparing")
    other = "w1" if spec["worker_id"] == "w0" else "w0"
    assert ws[other] == "cancelled"
    assert _finish(agent, run["id"], spec["worker_id"], 0, stopped=True).status_code == 200
    assert _get(TaskInstance, run["id"]).status == S.CANCELLED

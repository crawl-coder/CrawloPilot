"""V3 P5 修复（审查对照计划 docs/v3-refactor-plan.md 的问题）：

1. 旧接口受 LEGACY_EXECUTORS 控制：旧 Agent 协议 410；旧节点连接类接口 410；/nodes/{id}/containers 弃用返回空；
   节点列表 / 详情 / 删除保留；Docker 镜像清理与服务器探测在函数内判断开关，探测端口取通道配置。
2. 旧 Agent 令牌只存哈希：迁移 p5_fixes 回填并清空明文、可回滚；创建 / 轮换只返回一次明文。
3. 单用户隔离：服务器返回 isolation；单用户不能设为全平台共享；已共享的列入待办；Agent 如实上报、令牌不在任务目录与环境里。
4. 单机暂停语义：paused_at；暂停超过 RUN_PAUSE_MAX_SECONDS 由 reaper 转 STOPPING 并下发 stop；Agent 心跳上报 paused_s。
"""
import hashlib
import importlib.util
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from conftest import API, auth
from app.core.config import settings
from app.core.time_utils import cn_now
from app.models import Node, NodeStatus, Server, TaskInstance, TaskStatus

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def legacy_off(monkeypatch):
    monkeypatch.setattr(settings, "LEGACY_EXECUTORS", False)


@pytest.fixture
def legacy_agent(db_session):
    node = Node(name="p5f-legacy-agent", host="10.1.2.3", connect_type="agent", status=NodeStatus.ONLINE,
                agent_token_hash=_sha("p5f-token"))
    db_session.add(node)
    db_session.commit()
    return node.id


# ---------------------------------------------------------------------------
# 1) 旧接口与开关
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("method,path,body", [
    ("post", "/nodes/agent/register", {"token": "x"}),
    ("post", "/nodes/agent/heartbeat", {"node_id": "{n}", "token": ""}),
    ("get", "/nodes/agent/tasks?node_id={n}", None),
    ("get", "/nodes/agent/tasks/1/status?node_id={n}", None),
    ("get", "/nodes/agent/tasks/1/code?node_id={n}", None),
    ("post", "/nodes/agent/tasks/1/logs", {"node_id": "{n}", "logs": "x"}),
    ("post", "/nodes/agent/tasks/1/report", {"node_id": "{n}", "status": "success"}),
])
def test_legacy_agent_protocol_gone_when_disabled(client, legacy_off, legacy_agent, method, path, body):
    kwargs = {"headers": _bearer("p5f-token")}
    if body is not None:
        kwargs["json"] = {k: (legacy_agent if v == "{n}" else v) for k, v in body.items()}
    resp = client.request(method.upper(), f"{API}{path.format(n=legacy_agent)}", **kwargs)
    assert resp.status_code == 410, resp.text
    assert "Agent v1" in resp.json()["detail"]


def test_legacy_agent_protocol_works_when_enabled(client, legacy_executors, legacy_agent):
    resp = client.post(f"{API}/nodes/agent/register", json={"token": "x"}, headers=_bearer("p5f-token"))
    assert resp.status_code == 200 and resp.json()["node_id"] == legacy_agent
    # 哈希比对：错误令牌 401
    assert client.post(f"{API}/nodes/agent/register", json={"token": "x"},
                       headers=_bearer("p5f-token-wrong")).status_code == 401


def test_legacy_node_endpoints_when_disabled(client, admin_token, legacy_off, legacy_agent, db_session):
    h = auth(admin_token)
    # 读接口保留（升级待办处理）
    listed = client.get(f"{API}/nodes", headers=h)
    assert listed.status_code == 200 and any(n["id"] == legacy_agent for n in listed.json())
    assert client.get(f"{API}/nodes/{legacy_agent}", headers=h).status_code == 200
    # 容器表弃用：空列表 + deprecated
    body = client.get(f"{API}/nodes/{legacy_agent}/containers", headers=h).json()
    assert body["containers"] == [] and body["deprecated"] is True
    # 需要连接旧节点的接口 410
    assert client.post(f"{API}/nodes/{legacy_agent}/test", headers=h).status_code == 410
    assert client.post(f"{API}/nodes/{legacy_agent}/activate", headers=h).status_code == 410
    assert client.post(f"{API}/nodes/health-check", headers=h).status_code == 410
    # 删除保留
    assert client.delete(f"{API}/nodes/{legacy_agent}", headers=h).status_code == 200
    db_session.expire_all()
    assert db_session.get(Node, legacy_agent) is None


def test_cleanup_docker_images_skips_when_disabled(monkeypatch, legacy_off, db_session):
    from app.services import docker_service, maintenance_service
    db_session.add(Node(name="p5f-docker", host="10.0.0.9", port=12375, connect_type="docker",
                        status=NodeStatus.ONLINE))
    db_session.commit()
    monkeypatch.setattr(docker_service, "DockerService",
                        lambda *a, **k: pytest.fail("旧执行器关闭时不应连接旧 Docker 节点"))
    assert maintenance_service.cleanup_docker_images() == 0


def test_cleanup_docker_images_uses_node_port(monkeypatch, legacy_executors, db_session):
    from app.services import docker_service, maintenance_service
    db_session.add(Node(name="p5f-docker2", host="10.0.0.10", port=12375, connect_type="docker",
                        status=NodeStatus.ONLINE))
    db_session.commit()
    seen = []

    class _Docker:
        def __init__(self, docker_host=None):
            seen.append(docker_host)

        def list_images(self):
            return []

    monkeypatch.setattr(docker_service, "DockerService", _Docker)
    maintenance_service.cleanup_docker_images()
    assert "tcp://10.0.0.10:12375" in seen
    assert maintenance_service.legacy_docker_host(Node(host="h", port=None)) == "tcp://h:2375"
    assert maintenance_service.legacy_docker_host(Node(host="h", docker_host="unix:///x.sock")) == "unix:///x.sock"


def _legacy_server(db_session, name):
    srv = Server(name=name, host="192.0.2.10")
    db_session.add(srv)
    db_session.commit()
    db_session.add_all([
        Node(name=f"{name}-ssh", host="192.0.2.10", connect_type="ssh", ssh_host="192.0.2.11", ssh_port=2222,
             server_id=srv.id, status=NodeStatus.OFFLINE),
        Node(name=f"{name}-docker", host="192.0.2.10", port=12375, connect_type="docker",
             docker_host="tcp://192.0.2.12:23750", server_id=srv.id, status=NodeStatus.OFFLINE),
    ])
    db_session.commit()
    return srv.id


def test_probe_legacy_disabled_does_not_connect(client, admin_token, monkeypatch, legacy_off, db_session):
    from app.services.node_service import NodeService
    from app.services.server_service import ServerService
    sid = _legacy_server(db_session, "p5f-probe-off")
    monkeypatch.setattr(ServerService, "_tcp_ping", lambda *a, **k: pytest.fail("不应探测旧通道"))
    monkeypatch.setattr(NodeService, "test_connection", lambda *a, **k: pytest.fail("不应握手旧通道"))
    resp = client.post(f"{API}/servers/{sid}/probe", headers=auth(admin_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["ports"] is None and body["legacy_disabled"] is True


def test_probe_uses_configured_ports(client, admin_token, monkeypatch, legacy_executors, db_session):
    from app.services.node_service import NodeService
    from app.services.server_service import ServerService
    sid = _legacy_server(db_session, "p5f-probe-on")
    pinged = []
    monkeypatch.setattr(ServerService, "_tcp_ping", lambda self, host, port: pinged.append((host, port)) or False)
    monkeypatch.setattr(NodeService, "test_connection", lambda *a, **k: {"status": "failed"})
    body = client.post(f"{API}/servers/{sid}/probe", headers=auth(admin_token)).json()
    assert ("192.0.2.11", 2222) in pinged and ("192.0.2.12", 23750) in pinged
    assert all(port not in (22, 2375) for _, port in pinged)
    assert body["ports"]["ssh_port"] == 2222 and body["ports"]["docker_port"] == 23750


# ---------------------------------------------------------------------------
# 2) 旧 Agent 令牌只存哈希
# ---------------------------------------------------------------------------
def test_create_and_rotate_store_only_hash(client, admin_token, legacy_executors, db_session):
    h = auth(admin_token)
    created = client.post(f"{API}/nodes", json={"name": "p5f-agent-new", "host": "h", "connect_type": "agent"},
                          headers=h).json()
    token = created["agent_token"]
    assert token
    db_session.expire_all()
    node = db_session.get(Node, created["id"])
    assert node.agent_token is None and node.agent_token_hash == _sha(token)
    assert token not in str(client.get(f"{API}/nodes/{node.id}", headers=h).json())

    rotated = client.post(f"{API}/nodes/{node.id}/agent-token/rotate", headers=h).json()["agent_token"]
    db_session.expire_all()
    node = db_session.get(Node, created["id"])
    assert rotated != token and node.agent_token is None and node.agent_token_hash == _sha(rotated)
    assert client.post(f"{API}/nodes/agent/register", json={"token": "x"}, headers=_bearer(rotated)).status_code == 200
    assert client.post(f"{API}/nodes/agent/register", json={"token": "x"}, headers=_bearer(token)).status_code == 401


def test_server_legacy_channel_returns_token_once(client, admin_token, legacy_executors, db_session):
    h = auth(admin_token)
    srv = Server(name="p5f-srv-channel", host="192.0.2.20")
    db_session.add(srv)
    db_session.commit()
    resp = client.post(f"{API}/servers/{srv.id}/nodes", json={"name": "p5f-ch-agent", "connect_type": "agent"},
                       headers=h)
    assert resp.status_code == 200, resp.text
    token = resp.json()["agent_token"]
    db_session.expire_all()
    node = db_session.get(Node, resp.json()["id"])
    assert token and node.agent_token is None and node.agent_token_hash == _sha(token)


_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p5f", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)


def _alembic(engine, fn, rev):
    with engine.begin() as conn:
        fn(migrate.alembic_config(conn), rev)


def test_migration_p5_fixes_backfill_and_downgrade(tmp_path):
    from alembic.script import ScriptDirectory
    assert ScriptDirectory.from_config(migrate.alembic_config()).get_revision("p5_fixes") is not None
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p5f.sqlite'}")
    _alembic(engine, command.upgrade, "p5_governance")
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO node (id, name, host, connect_type, agent_token) VALUES (1, 'a', 'h', 'agent', 'legacy-tok')")
        x("INSERT INTO node (id, name, host, connect_type, agent_token) VALUES (2, 's', 'h', 'ssh', NULL)")
        x("INSERT INTO task_instance (id, status, desired_state, desired_state_at, trigger, attempt) "
          "VALUES (1, 'PAUSED', 'pause', '2026-12-01 08:00:00', 'manual', 1)")
        x("INSERT INTO task_instance (id, status, desired_state, trigger, attempt) "
          "VALUES (2, 'RUNNING', 'run', 'manual', 1)")
    _alembic(engine, command.upgrade, "head")
    with engine.connect() as conn:
        rows = {r.id: r for r in conn.execute(sa.text("SELECT id, agent_token, agent_token_hash FROM node"))}
        runs = {r.id: r for r in conn.execute(sa.text("SELECT id, paused_at FROM task_instance"))}
    assert rows[1].agent_token is None and rows[1].agent_token_hash == _sha("legacy-tok")
    assert rows[2].agent_token is None and rows[2].agent_token_hash is None
    assert str(runs[1].paused_at)[:19] == "2026-12-01 08:00:00" and runs[2].paused_at is None
    assert "ix_node_agent_token_hash" in {i["name"] for i in sa.inspect(engine).get_indexes("node")}

    # 回滚：删除新列；明文无法恢复（旧 Agent 需重新轮换令牌）
    _alembic(engine, command.downgrade, "p5_governance")
    cols = {c["name"] for c in sa.inspect(engine).get_columns("node")}
    assert "agent_token_hash" not in cols and "agent_token" in cols
    assert "paused_at" not in {c["name"] for c in sa.inspect(engine).get_columns("task_instance")}
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT agent_token FROM node WHERE id = 1")).scalar() is None
    _alembic(engine, command.upgrade, "head")
    assert "agent_token_hash" in {c["name"] for c in sa.inspect(engine).get_columns("node")}
    engine.dispose()


# ---------------------------------------------------------------------------
# 3) 单用户隔离
# ---------------------------------------------------------------------------
def _server(db_session, name, *, isolation="single_user", team_id=1, is_local=False):
    srv = Server(name=name, host="192.0.2.30", team_id=team_id, is_local=is_local,
                 capabilities={"isolation": isolation} if isolation else None)
    db_session.add(srv)
    db_session.commit()
    return srv.id


def test_single_user_server_cannot_be_shared(client, admin_token, db_session):
    h = auth(admin_token)
    sid = _server(db_session, "p5f-single")
    detail = client.get(f"{API}/servers/{sid}", headers=h).json()
    assert detail["isolation"] == "single_user" and detail["isolation_shared_conflict"] is False
    resp = client.patch(f"{API}/servers/{sid}/admin", json={"team_id": None, "slots_total": 3}, headers=h)
    assert resp.status_code == 400 and "单用户" in resp.json()["detail"]
    db_session.expire_all()
    srv = db_session.get(Server, sid)
    assert srv.team_id == 1 and srv.slots_total == 0  # 先校验，其他字段也未改
    # 列表也返回 isolation
    listed = client.get(f"{API}/servers", headers=h).json()
    items = listed["items"] if isinstance(listed, dict) else listed
    assert next(s for s in items if s["id"] == sid)["isolation"] == "single_user"


def test_dual_user_or_unknown_server_can_be_shared(client, admin_token, db_session):
    h = auth(admin_token)
    for name, iso in (("p5f-dual", "dual_user"), ("p5f-unknown", None)):
        sid = _server(db_session, name, isolation=iso)
        resp = client.patch(f"{API}/servers/{sid}/admin", json={"team_id": None}, headers=h)
        assert resp.status_code == 200, resp.text
        assert resp.json()["team_id"] is None and resp.json()["isolation_shared_conflict"] is False


def test_single_user_shared_servers_todo(db_session):
    from app.services.server_service import single_user_shared_servers_todo
    shared = _server(db_session, "p5f-shared-single", team_id=None)
    _server(db_session, "p5f-local-single", team_id=None, is_local=True)  # 本机服务器只有管理员能用：不列
    _server(db_session, "p5f-team-single")  # 团队自有：不列
    _server(db_session, "p5f-shared-dual", team_id=None, isolation="dual_user")
    todo = single_user_shared_servers_todo(db_session)
    assert todo["key"] == "single_user_shared_servers" and todo["platform_only"] is True
    assert [i["id"] for i in todo["items"]] == [shared] and todo["count"] == 1


def _load_agent():
    from agent_loader import load_agent_v1
    return load_agent_v1()


def test_agent_reports_isolation_and_keeps_token_outside_runs(tmp_path):
    agentmod = _load_agent()
    agent = agentmod.Agent(agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path)]))
    caps = agent.capabilities()
    assert caps["isolation"] == "single_user" and caps["dual_user"] is False
    # 令牌文件 0600，位于任务运行目录（runs/）之外
    agent.setup_dirs()
    agent.save_token("cpn_abc_secret")
    assert (agent.token_path.stat().st_mode & 0o777) == 0o600
    assert agent.runs_dir not in agent.token_path.parents
    # 任务环境不含令牌（即使 Agent 自身环境里有）
    env = agentmod.build_child_env({"A": "1"}, base_env={"PATH": "/bin", "CRAWLO_AGENT_TOKEN": "cpn_abc_secret"})
    assert "cpn_abc_secret" not in env.values() and "CRAWLO_AGENT_TOKEN" not in env


def test_agent_heartbeat_reports_paused_seconds(tmp_path):
    import time
    agentmod = _load_agent()
    agent = agentmod.Agent(agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path)]))
    run_dir = tmp_path / "runs" / "5-1"
    run_dir.mkdir(parents=True)
    run = agentmod.Run(agent, run_dir, {"run_id": 5, "attempt": 1, "spec": {}, "state": "paused",
                                         "paused_since": time.time() - 30, "event_seq": 0, "events_acked": 0})
    rep = run.report()
    assert rep["state"] == "paused" and 29 <= rep["paused_s"] <= 40
    run.meta.update(state="running", paused_since=None)
    assert "paused_s" not in run.report()


# ---------------------------------------------------------------------------
# 4) 暂停语义
# ---------------------------------------------------------------------------
def _v1_run(db_session, server_id, status=TaskStatus.RUNNING, **fields):
    run = TaskInstance(server_id=server_id, status=status, spider_name="s", attempt=1, **fields)
    db_session.add(run)
    db_session.commit()
    return run.id


def test_paused_event_sets_and_clears_paused_at(db_session):
    from app.services import agent_v1
    sid = _server(db_session, "p5f-pause-ev")
    rid = _v1_run(db_session, sid)
    run = db_session.get(TaskInstance, rid)
    assert agent_v1._apply_event(db_session, run, {"type": "paused", "data": {}}) == "applied"
    db_session.expire_all()
    run = db_session.get(TaskInstance, rid)
    assert run.status == TaskStatus.PAUSED and run.paused_at is not None
    assert agent_v1._apply_event(db_session, run, {"type": "resumed", "data": {}}) == "applied"
    db_session.expire_all()
    run = db_session.get(TaskInstance, rid)
    assert run.status == TaskStatus.RUNNING and run.paused_at is None


def test_reaper_stops_runs_paused_too_long(db_session, monkeypatch):
    from app.services import agent_v1, run_reaper
    monkeypatch.setattr(settings, "RUN_PAUSE_MAX_SECONDS", 3600)
    sid = _server(db_session, "p5f-pause-max")
    now = cn_now()
    old = _v1_run(db_session, sid, TaskStatus.PAUSED, desired_state="pause", paused_at=now - timedelta(hours=2),
                  last_heartbeat_at=now)
    fresh = _v1_run(db_session, sid, TaskStatus.PAUSED, desired_state="pause",
                    paused_at=now - timedelta(minutes=10), last_heartbeat_at=now)
    legacy_fallback = _v1_run(db_session, sid, TaskStatus.PAUSED, desired_state="pause",
                              desired_state_at=now - timedelta(hours=3), last_heartbeat_at=now)  # 旧数据无 paused_at
    legacy_exec = _v1_run(db_session, None, TaskStatus.PAUSED, paused_at=now - timedelta(hours=5),
                          last_heartbeat_at=now)  # 旧执行面不受上限约束
    out = run_reaper.reap_once(db=db_session, now=now, heartbeat_checks=False)
    assert sorted(out["pause_expired"]) == sorted([old, legacy_fallback])
    db_session.expire_all()
    r = db_session.get(TaskInstance, old)
    assert r.status == TaskStatus.STOPPING and r.desired_state == "stop" and "RUN_PAUSE_MAX_SECONDS" in r.error_message
    assert db_session.get(TaskInstance, fresh).status == TaskStatus.PAUSED
    assert db_session.get(TaskInstance, legacy_exec).status == TaskStatus.PAUSED
    # 随心跳下发 stop（Agent 对暂停中的进程先 SIGCONT 再终止）
    cmds = agent_v1.pending_commands(db_session, sid, now=cn_now())
    assert {(c["run_id"], c["type"]) for c in cmds} >= {(old, "stop"), (legacy_fallback, "stop")}


def test_reaper_pause_max_zero_means_unlimited(db_session, monkeypatch):
    from app.services import run_reaper
    monkeypatch.setattr(settings, "RUN_PAUSE_MAX_SECONDS", 0)
    sid = _server(db_session, "p5f-pause-unlimited")
    now = cn_now()
    rid = _v1_run(db_session, sid, TaskStatus.PAUSED, paused_at=now - timedelta(days=30), last_heartbeat_at=now)
    assert run_reaper.reap_once(db=db_session, now=now, heartbeat_checks=False)["pause_expired"] == []
    db_session.expire_all()
    assert db_session.get(TaskInstance, rid).status == TaskStatus.PAUSED


def test_pause_max_default_is_24h():
    from app.core.config import Settings
    assert Settings.model_fields["RUN_PAUSE_MAX_SECONDS"].default == 86400

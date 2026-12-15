"""V3 P2 服务器管理：人设状态、管理通道（server_access）、删除约束（N6）、健康检查不覆盖人设状态（N3）、
安装 / 升级 / 诊断后台作业（SSH 用 mock，N7 / N8）、一行安装命令。"""
import hashlib

import pytest

from conftest import API, auth
from app.core.config import settings
from app.core.database import SessionLocal
from app.models import (
    AuditLog, Node, NodeStatus, Schedule, ScheduleType, Server, ServerAccess, ServerJob, ServerStatus,
    TaskInstance, TaskStatus,
)
from app.services import agent_deploy_service as deploy
from app.services.node_service import NodeService
from app.services.server_service import ServerService

from test_agent_protocol_v1 import (  # noqa: F401
    _get, _update, agent_factory, enroll_token, make_server, queued_run,
)

S = TaskStatus


def _db():
    return SessionLocal()


# ---------------------------------------------------------------------------
# 人设状态
# ---------------------------------------------------------------------------
def test_admin_update_and_disable_revokes_token(client, admin_token, user_token, agent_factory, seed):
    agent = agent_factory()
    sid = agent.server_id
    url = f"{API}/servers/{sid}/admin"
    assert client.patch(url, json={"admin_state": "draining"}, headers=auth(user_token)).status_code == 403
    assert client.patch(url, json={"admin_state": "bogus"}, headers=auth(admin_token)).status_code == 400

    resp = client.patch(url, json={"admin_state": "draining", "slots_total": 3, "labels": {"region": "sh"},
                                   "team_id": seed["team_a"]}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["admin_state"] == "draining" and body["slots_total"] == 3 and body["agent"]["capacity"] == 3
    assert body["labels"] == {"region": "sh"} and body["team_id"] == seed["team_a"]
    assert agent.heartbeat().json()["drain"] is True
    # team_id 显式 null = 改为全平台共享
    assert client.patch(url, json={"team_id": None}, headers=auth(admin_token)).json()["team_id"] is None

    resp = client.patch(url, json={"admin_state": "disabled"}, headers=auth(admin_token))
    assert resp.status_code == 200
    srv = _get(Server, sid)
    assert srv.token_hash is None and srv.agent_state == "offline"
    assert agent.heartbeat().status_code == 401
    # 停用的服务器不能再生成注册令牌
    assert client.post(f"{API}/servers/{sid}/enroll-token", headers=auth(admin_token)).status_code == 409
    with _db() as db:
        log = db.query(AuditLog).filter(AuditLog.action == "server.admin").order_by(AuditLog.id.desc()).first()
        assert log is not None and log.result == "success"


def test_list_team_scoping(client, admin_token, user_token, make_server, seed):
    shared = make_server()
    mine = make_server(team_id=seed["team_a"])
    other = make_server(team_id=seed["team_b"])
    ids = {i["id"] for i in client.get(f"{API}/servers", headers=auth(user_token)).json()["items"]}
    assert ids == {shared, mine}
    assert client.get(f"{API}/servers/{other}", headers=auth(user_token)).status_code == 404
    assert client.get(f"{API}/servers", headers=auth(admin_token)).json()["total"] == 3


def test_health_check_keeps_admin_state(client, admin_token, agent_factory, db_session, monkeypatch):
    """N3：后台健康检查、旧 Agent 心跳都不覆盖人设状态；v1 服务器不做 TCP 探活"""
    agent = agent_factory()
    sid = agent.server_id
    node = Node(name="ssh-1", host="10.0.0.99", connect_type="ssh", status=NodeStatus.ONLINE, server_id=sid)
    db_session.add(node)
    db_session.commit()
    assert client.post(f"{API}/servers/{sid}/maintenance", headers=auth(admin_token)).status_code == 200
    assert _get(Node, node.id).status == NodeStatus.MAINTENANCE

    monkeypatch.setattr(NodeService, "_test_tcp_ping", lambda *a, **k: {"status": "connected"})
    monkeypatch.setattr(ServerService, "_tcp_ping", lambda *a, **k: pytest.fail("v1 服务器不应做 TCP 探活"))
    with _db() as db:
        NodeService(db).check_all_nodes_health_light()
        ServerService(db).aggregate_all_servers()
    assert _get(Node, node.id).status == NodeStatus.MAINTENANCE
    srv = _get(Server, sid)
    assert srv.admin_state == "maintenance" and srv.status == ServerStatus.MAINTENANCE

    # draining 同理；聚合只写旧 status，按 Agent 心跳
    client.patch(f"{API}/servers/{sid}/admin", json={"admin_state": "draining"}, headers=auth(admin_token))
    with _db() as db:
        ServerService(db).aggregate_all_servers()
    srv = _get(Server, sid)
    assert srv.admin_state == "draining" and srv.status == ServerStatus.ONLINE
    resp = client.post(f"{API}/servers/{sid}/probe", headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["ports"] is None
    assert _get(Server, sid).admin_state == "draining"


# ---------------------------------------------------------------------------
# 管理通道
# ---------------------------------------------------------------------------
def test_access_crud_never_echoes_secret(client, admin_token, user_token, make_server):
    sid = make_server()
    url = f"{API}/servers/{sid}/access"
    assert client.get(url, headers=auth(admin_token)).json()["configured"] is False
    assert client.put(url, json={"user": "ops"}, headers=auth(user_token)).status_code == 403
    secret = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAsupersecret\n-----END OPENSSH PRIVATE KEY-----"
    resp = client.put(url, json={"user": "ops", "port": 2222, "auth_type": "key", "secret": secret},
                      headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert "supersecret" not in resp.text and resp.json()["has_secret"] is True
    got = client.get(url, headers=auth(admin_token))
    assert "supersecret" not in got.text and got.json()["user"] == "ops" and got.json()["port"] == 2222
    with _db() as db:
        row = db.query(ServerAccess).filter(ServerAccess.server_id == sid).one()
        assert row.secret_enc and "supersecret" not in row.secret_enc   # 加密存储
        logs = db.query(AuditLog).filter(AuditLog.action == "server.access.update").all()
        assert logs and all("supersecret" not in (str(log.changes) + str(log.detail)) for log in logs)
    # 不传 secret = 保持；传空串 = 清除
    client.put(url, json={"host": "10.1.1.1"}, headers=auth(admin_token))
    assert client.get(url, headers=auth(admin_token)).json()["has_secret"] is True
    client.put(url, json={"secret": ""}, headers=auth(admin_token))
    assert client.get(url, headers=auth(admin_token)).json()["has_secret"] is False
    assert client.delete(url, headers=auth(admin_token)).status_code == 200
    assert client.get(url, headers=auth(admin_token)).json()["configured"] is False


# ---------------------------------------------------------------------------
# 删除（N6）
# ---------------------------------------------------------------------------
def test_delete_server_constraints(client, admin_token, agent_factory, queued_run, db_session, seed):
    agent = agent_factory()
    sid = agent.server_id
    name = _get(Server, sid).name
    node = Node(name="old-ssh", host="10.0.0.77", connect_type="ssh", status=NodeStatus.OFFLINE, server_id=sid)
    db_session.add(node)
    db_session.commit()
    node_id = node.id
    active = queued_run(server_id=sid)
    resp = client.delete(f"{API}/servers/{sid}", headers=auth(admin_token))
    assert resp.status_code == 409 and "活跃运行" in resp.json()["detail"]

    _update(TaskInstance, active, status=S.SUCCESS)
    old_on_node = queued_run(node_id=node_id, status=S.FAILED)
    running_on_node = queued_run(node_id=node_id, status=S.RUNNING)
    assert client.delete(f"{API}/servers/{sid}", headers=auth(admin_token)).status_code == 409
    _update(TaskInstance, running_on_node, status=S.CANCELLED)

    run = _get(TaskInstance, active)
    sched = Schedule(project_id=run.project_id, spider_id=run.spider_id, spider_name="x", server_id=sid,
                     target={"server_id": sid}, schedule_type=ScheduleType.INTERVAL, interval_seconds=3600,
                     enabled=False)
    db_session.add(sched)
    db_session.commit()
    resp = client.delete(f"{API}/servers/{sid}", headers=auth(admin_token))
    assert resp.status_code == 409 and "调度" in resp.json()["detail"]
    db_session.delete(sched)
    db_session.commit()

    resp = client.delete(f"{API}/servers/{sid}", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert _get(Server, sid) is None and _get(Node, node_id) is None
    for rid in (active, old_on_node):
        r = _get(TaskInstance, rid)
        assert r.server_id is None and r.node_id is None and r.server_name == name
    data = client.get(f"{API}/runs/{active}", headers=auth(admin_token)).json()
    assert data["server_name"] == name and data["server"] == {"id": None, "name": name}


def test_delete_node_constraints(client, admin_token, queued_run, db_session):
    node = Node(name="lonely", host="10.0.0.5", connect_type="ssh", status=NodeStatus.OFFLINE)
    db_session.add(node)
    db_session.commit()
    rid = queued_run(node_id=node.id, status=S.RUNNING)
    resp = client.delete(f"{API}/nodes/{node.id}", headers=auth(admin_token))
    assert resp.status_code == 400 and "活跃运行" in resp.json()["detail"]
    _update(TaskInstance, rid, status=S.SUCCESS)
    assert client.delete(f"{API}/nodes/{node.id}", headers=auth(admin_token)).status_code == 200
    r = _get(TaskInstance, rid)
    assert r.node_id is None and r.server_name == "lonely"


# ---------------------------------------------------------------------------
# 安装 / 升级 / 诊断作业（SSH mock）
# ---------------------------------------------------------------------------
class FakeSsh:
    """记录上传与命令；执行安装脚本时模拟 Agent 启动后 hello（写 boot_id / agent_state）"""

    instances = []

    def __init__(self, server_id, fingerprint="SHA256:abc", hello=True, fail_install=False):
        self.server_id = server_id
        self.fingerprint = fingerprint
        self.hello = hello
        self.fail_install = fail_install
        self.files = {}
        self.commands = []
        self.closed = False
        FakeSsh.instances.append(self)

    def host_key_fingerprint(self):
        return self.fingerprint

    def put_bytes(self, data, path, mode=0o600):
        self.files[path] = (data, mode)

    def run(self, command, timeout=300):
        self.commands.append(command)
        if "install.sh" in command:
            if self.fail_install:
                return "", "[crawlo-agent] 失败: 需要 Python >= 3.10", 1
            if self.hello:
                with SessionLocal() as db:
                    srv = db.get(Server, self.server_id)
                    srv.boot_id = f"boot-{len(self.commands)}"
                    srv.agent_state = "online"
                    srv.agent_version = "1.0.0"
                    srv.token_hash = srv.token_hash or "x" * 64
                    db.commit()
            return "[crawlo-agent] 完成", "", 0
        if "is-active" in command:
            return "active\n", "", 0
        return "", "", 0

    def close(self):
        self.closed = True


@pytest.fixture
def agent_file(tmp_path, monkeypatch):
    path = tmp_path / "crawlo_agent_v1.py"
    path.write_text('AGENT_VERSION = "1.0.0"\nprint("agent")\n')
    monkeypatch.setattr(deploy, "AGENT_V1_SCRIPT", path)
    monkeypatch.setattr(settings, "AGENT_INSTALL_HELLO_WAIT_SECONDS", 1)
    return path


@pytest.fixture
def fake_ssh(monkeypatch):
    FakeSsh.instances = []
    opts = {}

    def connect(access, server):
        return FakeSsh(server.id, **opts)
    monkeypatch.setattr(deploy, "ssh_connect", connect)
    return opts


def _with_access(client, admin_token, sid, user="root"):
    resp = client.put(f"{API}/servers/{sid}/access", json={"user": user, "auth_type": "password", "secret": "pw"},
                      headers=auth(admin_token))
    assert resp.status_code == 200, resp.text


def _run_job(client, admin_token, sid, kind, **body):
    resp = client.post(f"{API}/servers/{sid}/agent/{kind}", json=body or None, headers=auth(admin_token))
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["id"]
    assert deploy.wait_job(job_id, 30)
    return client.get(f"{API}/servers/{sid}/jobs/{job_id}", headers=auth(admin_token)).json()


def test_install_job_success(client, admin_token, make_server, agent_file, fake_ssh):
    sid = make_server()
    _with_access(client, admin_token, sid, user="deploy")
    job = _run_job(client, admin_token, sid, "install", server_url="https://pilot.example.com", stop_legacy=True)
    assert job["status"] == "succeeded", job
    assert "Agent 已上线" in job["message"]
    ssh = FakeSsh.instances[-1]
    assert ssh.closed
    uploads = {p.rsplit("/", 1)[1]: v for p, v in ssh.files.items()}
    token, mode = uploads["enroll_token"]
    assert token.startswith(b"cpe_") and mode == 0o600
    assert uploads["crawlo_agent_v1.py"][0] == agent_file.read_bytes()
    script = uploads["install.sh"][0].decode()
    assert "KillMode=process" in script and "User=crawlo-agent" in script and "cpe_" not in script
    assert "systemctl restart crawlo-agent-v1" in script
    install_cmd = next(c for c in ssh.commands if "install.sh" in c)
    assert install_cmd.startswith("sudo -n sh ") and "--enroll-token-file" in install_cmd
    assert "--stop-legacy" in install_cmd and "cpe_" not in install_cmd
    assert token.decode() not in job["log"]
    with _db() as db:
        assert db.query(ServerAccess).filter(ServerAccess.server_id == sid).one().host_key_fingerprint == "SHA256:abc"
        srv = db.get(Server, sid)
        assert srv.enroll_token_hash == hashlib.sha256(token).hexdigest()   # 令牌只存哈希
    jobs = client.get(f"{API}/servers/{sid}/jobs", headers=auth(admin_token)).json()["items"]
    assert jobs[0]["id"] == job["id"] and "log" not in jobs[0]


def test_upgrade_restarts_and_waits_for_new_hello(client, admin_token, agent_factory, agent_file, fake_ssh):
    agent = agent_factory()
    sid = agent.server_id
    _with_access(client, admin_token, sid)
    job = _run_job(client, admin_token, sid, "upgrade", server_url="https://pilot.example.com")
    assert job["status"] == "succeeded", job
    ssh = FakeSsh.instances[-1]
    cmd = next(c for c in ssh.commands if "install.sh" in c)
    assert cmd.startswith("sh ") and "--upgrade" in cmd and "enroll_token" not in cmd
    assert not any(p.endswith("enroll_token") for p in ssh.files)


def test_install_job_failures(client, admin_token, make_server, agent_file, fake_ssh, monkeypatch):
    sid = make_server()
    job = _run_job(client, admin_token, sid, "install", server_url="https://pilot.example.com")
    assert job["status"] == "failed" and "管理通道" in job["message"]

    _with_access(client, admin_token, sid)
    fake_ssh["fail_install"] = True
    job = _run_job(client, admin_token, sid, "install", server_url="https://pilot.example.com")
    assert job["status"] == "failed" and "退出码 1" in job["message"] and "Python" in job["log"]

    fake_ssh.update(fail_install=False, hello=False)
    job = _run_job(client, admin_token, sid, "install", server_url="https://pilot.example.com")
    assert job["status"] == "failed" and "hello" in job["message"]

    fake_ssh.update(hello=True, fingerprint="SHA256:other")
    job = _run_job(client, admin_token, sid, "install", server_url="https://pilot.example.com")
    assert job["status"] == "failed" and "指纹不符" in job["message"]

    # 升级要求已注册过
    fresh = make_server()
    _with_access(client, admin_token, fresh)
    job = _run_job(client, admin_token, fresh, "upgrade", server_url="https://pilot.example.com")
    assert job["status"] == "failed" and "先执行安装" in job["message"]

    monkeypatch.setattr(deploy, "AGENT_V1_SCRIPT", agent_file.parent / "missing.py")
    job = _run_job(client, admin_token, fresh, "install", server_url="https://pilot.example.com")
    assert job["status"] == "failed" and "缺少 Agent v1 客户端文件" in job["message"]


def test_diagnose_and_concurrent_job_rejected(client, admin_token, make_server, agent_file, fake_ssh, db_session):
    sid = make_server()
    _with_access(client, admin_token, sid)
    job = _run_job(client, admin_token, sid, "diagnose", server_url="https://pilot.example.com")
    assert job["status"] == "succeeded" and "active" in job["message"]
    db_session.add(ServerJob(server_id=sid, type="install", status="running"))
    db_session.commit()
    resp = client.post(f"{API}/servers/{sid}/agent/install", json={"server_url": "https://pilot.example.com"},
                       headers=auth(admin_token))
    assert resp.status_code == 409


def test_job_endpoints_require_platform_nodes(client, user_token, make_server):
    sid = make_server()
    for kind in ("install", "upgrade", "diagnose", "install-command"):
        assert client.post(f"{API}/servers/{sid}/agent/{kind}", headers=auth(user_token)).status_code == 403
    assert client.get(f"{API}/servers/{sid}/jobs", headers=auth(user_token)).status_code == 403
    assert client.get(f"{API}/servers/{sid}/access", headers=auth(user_token)).status_code == 403


def test_one_line_install_command(client, admin_token, make_server, agent_file):
    sid = make_server()
    resp = client.post(f"{API}/servers/{sid}/agent/install-command",
                       json={"server_url": "https://pilot.example.com/"}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    token = data["enroll_token"]
    assert token.startswith("cpe_") and token in data["command"]
    assert data["command"].startswith("curl -fsSL 'https://pilot.example.com/api/v1/agent-install/install.sh'")
    assert "--server 'https://pilot.example.com'" in data["command"] and data["agent_version"] == "1.0.0"
    script = client.get(f"{API}/agent-install/install.sh")
    assert script.status_code == 200 and "cpe_" not in script.text
    assert hashlib.sha256(agent_file.read_bytes()).hexdigest() in script.text
    f = client.get(f"{API}/agent-install/crawlo_agent_v1.py")
    assert f.status_code == 200 and f.headers["X-Release-Sha256"] == hashlib.sha256(agent_file.read_bytes()).hexdigest()
    assert client.post(f"{API}/servers/{sid}/agent/install-command", json={"server_url": "ftp://x"},
                       headers=auth(admin_token)).status_code == 422


def test_unit_has_no_token_and_kills_only_daemon():
    unit = deploy.render_unit("https://pilot.example.com", python="/usr/bin/python3")
    assert "KillMode=process" in unit and "User=crawlo-agent" in unit
    assert "--enroll-token-file /var/lib/crawlo-agent/enroll_token" in unit and "--token" not in unit
    assert "ExecStart=/usr/bin/python3 /opt/crawlo-agent/crawlo_agent_v1.py --server https://pilot.example.com" in unit


def test_serialize_marks_legacy(client, admin_token, make_server, db_session):
    sid = make_server()
    db_session.add(Node(name="old-agent", host="10.0.0.1", connect_type="agent", status=NodeStatus.ONLINE,
                        server_id=sid, agent_version="0.2.3"))
    db_session.commit()
    data = client.get(f"{API}/servers/{sid}", headers=auth(admin_token)).json()
    assert data["legacy"]["needs_upgrade"] is True
    assert data["legacy"]["agent_nodes"][0]["agent_version"] == "0.2.3"
    assert data["runs_inflight"] == 0 and data["has_access"] is False

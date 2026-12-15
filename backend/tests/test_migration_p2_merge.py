"""迁移 p2_merge 的回填：在 SQLite 上按 p2_servers 建库造数据（旧节点 / 调度 / 运行），再 upgrade 断言。

使用独立的临时库，不使用 conftest 的测试 engine。"""
import base64
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p2", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)

HOST_KEY = base64.b64encode(b"ssh-ed25519-fake-public-key-bytes").decode()
FP = "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(HOST_KEY)).digest()).decode().rstrip("=")


def _upgrade(engine, rev):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


@pytest.fixture
def p2_db(tmp_path, monkeypatch):
    kh = tmp_path / "known_hosts"
    kh.write_text(f"10.0.0.2 ssh-ed25519 {HOST_KEY}\n[10.0.0.9]:2222 ssh-rsa {HOST_KEY}\n")
    monkeypatch.setenv("SSH_KNOWN_HOSTS", str(kh))
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p2.sqlite'}")
    _upgrade(engine, "p2_servers")
    now = "2026-01-01 00:00:00"
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 't', 't', :n)", n=now)
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'p', 1)")
        x("INSERT INTO spider (id, name, project_id) VALUES (1, 's', 1)")
        # 已有服务器：host 与节点 4 相同（大小写不同）
        x("INSERT INTO server (id, name, host, status, admin_state, agent_state, is_local, slots_total, capabilities) "
          "VALUES (1, 'existing', 'Box.Example.com', 'UNKNOWN', 'active', 'never_enrolled', 0, 0, :c)",
          c=json.dumps({"os": "Linux"}))
        nodes = [
            # id, name, host, connect_type, ssh_host, ssh_port, ssh_user, ssh_pwd, ssh_key, agent_token, agent_version, server_id
            (1, "agent-a", "10.0.0.1", "agent", None, 22, "root", None, None, "legacy-token-123", "0.2.3", None),
            (2, "ssh-a", "10.0.0.2", "ssh", "10.0.0.2", 22, "ops", "gAAAA-encrypted-pw", None, None, None, None),
            (3, "docker-a", "10.0.0.2", "docker", None, 22, "root", None, None, None, None, None),
            (4, "ssh-box", "box.example.com", "ssh", None, 22, "root", None, "gAAAA-encrypted-key", None, None, None),
            (5, "existing", "10.0.0.9", "ssh", "10.0.0.9", 2222, "root", "pw2", None, None, None, None),  # 重名
            (6, "linked", "10.0.0.50", "ssh", None, 22, "root", "pw3", None, None, None, 1),  # 已关联
        ]
        for n in nodes:
            x("INSERT INTO node (id, name, host, port, connect_type, ssh_host, ssh_port, ssh_user, ssh_pwd, ssh_key, "
              "agent_token, agent_version, server_id, status, labels, cpu_cores) VALUES "
              "(:i, :n, :h, 22, :t, :sh, :sp, :su, :pw, :k, :tok, :v, :sid, 'ONLINE', :l, 4)",
              i=n[0], n=n[1], h=n[2], t=n[3], sh=n[4], sp=n[5], su=n[6], pw=n[7], k=n[8], tok=n[9], v=n[10],
              sid=n[11], l=json.dumps({"zone": "a"}))
        x("INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type, node_id) "
          "VALUES (1, 1, 1, 's', 'CRON', 2), (2, 1, 1, 's', 'CRON', NULL)")
        runs = [(1, 2, "SUCCESS"), (2, 2, "RUNNING"), (3, 1, "FAILED"), (4, 1, "PENDING"), (5, None, "SUCCESS")]
        for rid, node_id, status in runs:
            x("INSERT INTO task_instance (id, spider_id, node_id, status, trigger, attempt, desired_state, created_at) "
              "VALUES (:i, 1, :n, :s, 'manual', 1, 'run', :c)", i=rid, n=node_id, s=status, c=now)
    yield engine
    engine.dispose()


def test_p2_merge_backfill(p2_db):
    engine = p2_db
    _upgrade(engine, "p2_merge")
    with engine.connect() as conn:
        q = lambda sql, **p: conn.execute(sa.text(sql), p).fetchall()  # noqa: E731
        node_server = dict(q("SELECT id, server_id FROM node"))
        # 按 ssh_host / host 归并：2、3 同一台；4 关联到已有服务器（host 不区分大小写）；6 原样
        assert node_server[2] == node_server[3]
        assert node_server[4] == 1 and node_server[6] == 1
        assert len(set(node_server.values())) == 4      # existing、10.0.0.1、10.0.0.2、10.0.0.9
        servers = {r[0]: r for r in q("SELECT id, name, host, status, admin_state, agent_state, team_id, "
                                      "capabilities, token_hash, labels FROM server")}
        s_agent, s_ssh, s_dup = servers[node_server[1]], servers[node_server[2]], servers[node_server[5]]
        assert s_agent[1] == "agent-a" and s_agent[2] == "10.0.0.1"
        assert s_agent[3] == "UNKNOWN" and s_agent[4] == "active" and s_agent[5] == "never_enrolled"
        assert s_agent[6] is None and json.loads(s_agent[9]) == {"zone": "a"}
        assert s_dup[1] == "existing-node5"             # 重名加后缀
        # agent：令牌不迁移，只标记旧 Agent
        caps = json.loads(s_agent[7])
        assert caps == {"legacy_agent": True, "legacy_agent_version": "0.2.3"} and s_agent[8] is None
        assert q("SELECT agent_token FROM node WHERE id = 1")[0][0] == "legacy-token-123"
        # docker + ssh 同机
        assert json.loads(s_ssh[7]) == {"legacy_ssh": True, "legacy_docker": True}
        # 已有服务器保留原能力并合并标记
        assert json.loads(servers[1][7]) == {"os": "Linux", "legacy_ssh": True}

        access = {r[0]: r for r in q("SELECT server_id, host, port, user, auth_type, secret_enc, "
                                     "host_key_fingerprint FROM server_access")}
        a = access[node_server[2]]
        assert a[1] is None and a[2] == 22 and a[3] == "ops" and a[4] == "password"
        assert a[5] == "gAAAA-encrypted-pw" and a[6] == FP           # 密文原样；指纹取 known_hosts
        b = access[1]                                                # 已有服务器：取 id 最小的 SSH 节点（4）
        assert b[4] == "key" and b[5] == "gAAAA-encrypted-key" and b[6] is None and b[1] is None  # 与 server.host 相同（不区分大小写）
        c = access[node_server[5]]
        assert c[2] == 2222 and c[6] == FP                            # 非 22 端口按 [host]:port 查
        assert node_server[1] not in access                           # agent / docker 不建管理通道

        assert dict(q("SELECT id, server_id FROM schedule")) == {1: node_server[2], 2: None}
        runs = dict(q("SELECT id, server_id FROM task_instance"))
        # 只回填终态运行；活跃的旧运行留给旧执行器
        assert runs == {1: node_server[2], 2: None, 3: node_server[1], 4: None, 5: None}
        assert q("SELECT target, server_name FROM task_instance WHERE id = 1")[0] == (None, None)

    # 幂等：再跑一次回填不产生新行
    spec = importlib.util.spec_from_file_location("p2_merge_mod", BACKEND_DIR / "alembic" / "versions" / "p2_merge.py")
    p2 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(p2)
    with engine.begin() as conn:
        stats = p2.merge_nodes(conn, known={})
    assert stats == {"servers_created": 0, "nodes_linked": 0, "access_created": 0, "schedules": 0, "runs": 0}


def test_p2_merge_downgrade_keeps_servers(p2_db):
    engine = p2_db
    _upgrade(engine, "p2_merge")
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), "p2_servers")
    insp = sa.inspect(engine)
    assert "server_job" not in insp.get_table_names()
    assert "target" not in {c["name"] for c in insp.get_columns("task_instance")}
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM server")).scalar() == 4

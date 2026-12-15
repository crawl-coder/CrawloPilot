"""V3 P2 本机 Agent 取代本地执行器：

- "本地"运行（不选目标）在有在线本机服务器（server.is_local）时变为该服务器的 v1 运行；没有时回退旧本地执行器
  并提示部署本机 Agent；LOCAL_EXECUTION_MODE=legacy 强制旧执行器；
- 权限不变：LOCAL_EXECUTOR_ENABLED 开关 + 仅管理员；本机服务器即使显式指定也仅管理员可用，
  且不参与标签 / 任意目标的匹配；
- scripts/setup_local_agent.py：幂等地创建本机服务器、写注册令牌文件；
- Agent 心跳成功后写本地心跳文件（local-agent 容器健康检查用）。
"""
import importlib.util
import os
import stat
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from agent_loader import load_agent_v1
from conftest import API, auth
from app.core.config import settings
from app.core.time_utils import cn_now
from app.models import DeployMode, Server, TaskInstance
from app.services import run_service, task_service

from test_agent_protocol_v1 import (  # noqa: F401  契约测试的 Agent 与 fixtures
    Agent, _get, agent_factory, enroll_token, make_server,
)
from test_runs_api_p2 import coded_spider, no_legacy_dispatch  # noqa: F401

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


@pytest.fixture
def legacy_calls(monkeypatch):
    """记录旧本地执行器的派发（不真正起进程）"""
    calls = []

    def fake(spider, task, *a, **k):
        calls.append(task.id)
        return {"message": "本地执行", "task_id": task.id, "mode": "local"}
    monkeypatch.setattr(task_service, "_dispatch_local", fake)
    return calls


@pytest.fixture
def local_agent(agent_factory):
    """已注册、已 hello 的本机 Agent（server.is_local=true）"""
    return agent_factory(is_local=True, name="local")


def _run_local(client, token, spider_id):
    return client.post(f"{API}/spiders/{spider_id}/run", json={}, headers=auth(token))


# ---------------------------------------------------------------------------
# 本地运行 → 本机 Agent
# ---------------------------------------------------------------------------
def test_local_run_becomes_v1_run_on_local_server(client, admin_token, local_agent, coded_spider,
                                                  no_legacy_dispatch):
    spider = coded_spider()
    resp = _run_local(client, admin_token, spider["id"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "agent" and body["server_id"] == local_agent.server_id
    assert "本机 Agent" in body["message"] and "hint" not in body
    run = _get(TaskInstance, body["task_id"])
    assert run.server_id == local_agent.server_id and run.node_id is None
    assert run.deploy_mode == DeployMode.AGENT and run.target == {"server_id": local_agent.server_id}

    claimed = local_agent.claim()
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["run"]["run_id"] == body["task_id"]


def test_execution_tasks_entry_also_uses_local_agent(client, admin_token, local_agent, coded_spider,
                                                     no_legacy_dispatch):
    spider = coded_spider()
    resp = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"])}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deploy_mode"] == "agent" and body["server_id"] == local_agent.server_id
    assert body["hint"] is None


def test_no_local_agent_falls_back_to_legacy_with_hint(client, admin_token, coded_spider, legacy_calls,
                                                       agent_factory):
    agent_factory()  # 普通（非本机）服务器在线不影响"本地"的判定
    spider = coded_spider()
    resp = _run_local(client, admin_token, spider["id"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "local" and legacy_calls == [body["task_id"]]
    assert "本机 Agent" in body["hint"]
    run = _get(TaskInstance, body["task_id"])
    assert run.server_id is None and run.deploy_mode == DeployMode.LOCAL

    resp = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"])}, headers=auth(admin_token))
    assert resp.status_code == 200 and "本机 Agent" in resp.json()["hint"]


@pytest.mark.parametrize("state", ["stale_heartbeat", "offline", "draining", "never_enrolled"])
def test_unavailable_local_server_falls_back(client, admin_token, local_agent, coded_spider, legacy_calls,
                                             db_session, state):
    server = db_session.get(Server, local_agent.server_id)
    if state == "stale_heartbeat":
        server.last_heartbeat_at = cn_now() - timedelta(seconds=settings.AGENT_OFFLINE_AFTER_SECONDS + 30)
    elif state == "offline":
        server.agent_state = "offline"
    elif state == "draining":
        server.admin_state = "draining"
    else:
        server.agent_state, server.token_hash = "never_enrolled", None
    db_session.commit()
    spider = coded_spider()
    resp = _run_local(client, admin_token, spider["id"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "local" and len(legacy_calls) == 1


def test_legacy_mode_forces_local_executor(client, admin_token, local_agent, coded_spider, legacy_calls,
                                           monkeypatch):
    monkeypatch.setattr(settings, "LOCAL_EXECUTION_MODE", "legacy")
    spider = coded_spider()
    resp = _run_local(client, admin_token, spider["id"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "local" and len(legacy_calls) == 1


# ---------------------------------------------------------------------------
# 权限不变
# ---------------------------------------------------------------------------
def test_non_admin_local_run_still_rejected(client, user_token, local_agent, coded_spider, legacy_calls):
    spider = coded_spider(token=user_token)
    resp = _run_local(client, user_token, spider["id"])
    assert resp.status_code == 400 and resp.json()["detail"] == task_service.LOCAL_ADMIN_ONLY_MESSAGE
    assert legacy_calls == []


def test_local_executor_switch_still_required(client, admin_token, local_agent, coded_spider, legacy_calls,
                                              monkeypatch):
    monkeypatch.setenv("LOCAL_EXECUTOR_ENABLED", "false")
    spider = coded_spider()
    resp = _run_local(client, admin_token, spider["id"])
    assert resp.status_code == 400 and "LOCAL_EXECUTOR_ENABLED" in resp.json()["detail"]
    assert legacy_calls == []


def test_explicit_local_server_target_admin_only(client, admin_token, user_token, local_agent, coded_spider,
                                                 no_legacy_dispatch):
    spider = coded_spider(token=user_token)
    body = {"spider_id": spider["id"], "target": {"server_id": local_agent.server_id}}
    resp = client.post(f"{API}/runs", json=body, headers=auth(user_token))
    assert resp.status_code == 403 and resp.json()["detail"] == run_service.LOCAL_SERVER_ADMIN_ONLY_MESSAGE
    resp = client.post(f"{API}/runs", json=body, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text


def test_local_server_does_not_claim_any_or_label_runs(client, admin_token, local_agent, agent_factory,
                                                       coded_spider, no_legacy_dispatch, db_session):
    server = db_session.get(Server, local_agent.server_id)
    server.labels = {"local": "true", "zone": "a"}
    db_session.commit()
    spider = coded_spider()
    for target in ({"any": True}, {"labels": {"zone": "a"}}):
        resp = client.post(f"{API}/runs", json={"spider_id": spider["id"], "target": target},
                           headers=auth(admin_token))
        assert resp.status_code == 201, resp.text
    r = local_agent.claim()
    assert r.status_code == 200 and r.json()["run"] is None
    other = agent_factory(labels={"zone": "a"})
    assert other.claim().json()["run"] is not None


def test_scheduler_role_refuses_legacy_local_fallback(db_session, coded_spider, legacy_calls, monkeypatch, seed):
    """调度进程里没有本机 Agent 时不能用旧本地执行器（停止 / 日志依赖 api 进程）"""
    from app.models import User
    monkeypatch.setattr(settings, "PROCESS_ROLE", "scheduler")
    spider = coded_spider()
    admin = db_session.get(User, seed["admin"])
    with pytest.raises(run_service.RunCreateError) as e:
        run_service.create_run(db_session, spider_id=spider["id"], actor=admin, trigger="schedule")
    assert e.value.status_code == 409 and legacy_calls == []


def test_scheduler_role_uses_local_agent(db_session, coded_spider, local_agent, monkeypatch, seed,
                                         no_legacy_dispatch):
    from app.models import User
    monkeypatch.setattr(settings, "PROCESS_ROLE", "scheduler")
    spider = coded_spider()
    result = run_service.create_run(db_session, spider_id=spider["id"],
                                    actor=db_session.get(User, seed["admin"]), trigger="schedule")
    assert result["mode"] == "agent" and result["server_id"] == local_agent.server_id


# ---------------------------------------------------------------------------
# scripts/setup_local_agent.py
# ---------------------------------------------------------------------------
def _load_setup_script():
    spec = importlib.util.spec_from_file_location("setup_local_agent_under_test",
                                                  SCRIPTS_DIR / "setup_local_agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_setup_local_agent_idempotent_and_enrollable(client, tmp_path, db_session, capsys):
    script = _load_setup_script()
    token_file = tmp_path / "state" / "enroll_token"

    assert script.main(["--token-file", str(token_file)]) == 0
    servers = db_session.query(Server).filter(Server.is_local.is_(True)).all()
    assert len(servers) == 1 and servers[0].name == settings.LOCAL_AGENT_SERVER_NAME
    assert servers[0].team_id is None and servers[0].admin_state == "active"
    token = token_file.read_text().strip()
    assert token.startswith("cpe_") and stat.S_IMODE(os.stat(token_file).st_mode) == 0o600
    assert token not in capsys.readouterr().out  # 不打印令牌明文

    # 再跑一次：沿用文件里仍然有效的令牌，不新建服务器
    assert script.main(["--token-file", str(token_file)]) == 0
    assert token_file.read_text().strip() == token
    assert db_session.query(Server).filter(Server.is_local.is_(True)).count() == 1
    assert "沿用" in capsys.readouterr().out

    # 用该令牌注册
    agent = Agent(client, servers[0].id)
    resp = agent.enroll(token)
    assert resp.status_code == 200, resp.text
    token_file.unlink()  # Agent 注册后会删除令牌文件

    # 已注册：不再写文件
    assert script.main(["--token-file", str(token_file)]) == 0
    assert not token_file.exists() and "已注册" in capsys.readouterr().out

    # --reenroll：吊销并重新签发
    assert script.main(["--token-file", str(token_file), "--reenroll"]) == 0
    new_token = token_file.read_text().strip()
    assert new_token != token
    db_session.expire_all()
    assert db_session.get(Server, servers[0].id).token_hash is None
    assert Agent(client, servers[0].id).enroll(new_token).status_code == 200


def test_setup_local_agent_replaces_expired_token_file(tmp_path, db_session):
    script = _load_setup_script()
    token_file = tmp_path / "enroll_token"
    assert script.main(["--token-file", str(token_file)]) == 0
    first = token_file.read_text()
    server = db_session.query(Server).filter(Server.is_local.is_(True)).one()
    server.enroll_expires_at = cn_now() - timedelta(seconds=1)
    db_session.commit()
    assert script.main(["--token-file", str(token_file)]) == 0
    assert token_file.read_text() != first


def test_setup_local_agent_name_conflict(tmp_path, make_server, capsys):
    make_server(name="local")
    script = _load_setup_script()
    assert script.main(["--token-file", str(tmp_path / "t")]) == 1
    assert "--name" in capsys.readouterr().err
    assert script.main(["--token-file", str(tmp_path / "t"), "--name", "control-plane"]) == 0


# ---------------------------------------------------------------------------
# Agent 本地心跳文件
# ---------------------------------------------------------------------------
def test_agent_writes_heartbeat_file_after_successful_heartbeat(tmp_path):
    agentmod = load_agent_v1()
    agent = agentmod.Agent(agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path)]))
    hb = tmp_path / agentmod.HEARTBEAT_FILE
    calls = {"n": 0}

    def ok_once():
        calls["n"] += 1
        agent.stopping.set()

    agent.need_hello = False
    agent.heartbeat_once = ok_once
    agent.maybe_rotate_token = lambda: None
    agent.maybe_gc = lambda force=False: None
    t = threading.Thread(target=agent.heartbeat_loop)
    t.start()
    t.join(5)
    assert calls["n"] == 1 and hb.exists()
    import time
    assert abs(time.time() - float(hb.read_text())) < 10

    # 心跳失败：不更新
    hb.unlink()
    agent.stopping.clear()

    def fail_once():
        agent.stopping.set()
        raise agentmod.NetError("down")
    agent.heartbeat_once = fail_once
    t = threading.Thread(target=agent.heartbeat_loop)
    t.start()
    t.join(5)
    assert not hb.exists()

"""S6：节点接口不返回 agent_token（仅创建时对管理员返回一次）；Agent 任务级接口校验任务归属。"""
import pytest

from conftest import API, auth

# 本模块测旧执行器 / 旧节点路径：3.0 起 LEGACY_EXECUTORS 默认关闭，这里显式开启
pytestmark = pytest.mark.usefixtures("legacy_executors")



def _create_agent_node(client, admin_token, name):
    resp = client.post(f"{API}/nodes", json={"name": name, "host": f"{name}.local", "connect_type": "agent"},
                       headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["agent_token"]           # 创建时返回一次
    return body


@pytest.fixture
def agents(client, admin_token, make_spider, db_session, upload_dir):
    from app.models import DeployMode, TaskInstance, TaskStatus
    n1 = _create_agent_node(client, admin_token, "agent-1")
    n2 = _create_agent_node(client, admin_token, "agent-2")
    spider = make_spider()
    code_dir = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
    code_dir.mkdir(parents=True)
    (code_dir / "run.py").write_text("print(1)\n")
    task = TaskInstance(spider_id=spider["id"], spider_name="s", node_id=n2["id"],
                        deploy_mode=DeployMode.AGENT, status=TaskStatus.RUNNING)
    db_session.add(task)
    db_session.commit()
    return {"n1": n1, "n2": n2, "task_id": task.id}


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_node_responses_never_contain_token(client, admin_token, user_token, agents):
    for token in (admin_token, user_token):
        listed = client.get(f"{API}/nodes", headers=auth(token)).json()
        assert listed and all("agent_token" not in n for n in listed)
        detail = client.get(f"{API}/nodes/{agents['n1']['id']}", headers=auth(token)).json()
        assert "agent_token" not in detail
        assert agents["n1"]["agent_token"] not in str(detail)
    updated = client.put(f"{API}/nodes/{agents['n1']['id']}", json={"labels": {"a": "b"}},
                         headers=auth(admin_token)).json()
    assert "agent_token" not in updated


def test_list_nodes_does_not_wipe_tokens(client, admin_token, agents, db_session):
    """库里只存令牌哈希（p5_fixes）；列表不改动它"""
    import hashlib
    from app.models import Node
    client.get(f"{API}/nodes", headers=auth(admin_token))
    db_session.expire_all()
    node = db_session.get(Node, agents["n1"]["id"])
    assert node.agent_token is None
    assert node.agent_token_hash == hashlib.sha256(agents["n1"]["agent_token"].encode()).hexdigest()


@pytest.mark.parametrize("method,path_tpl,body", [
    ("get", "/nodes/agent/tasks/{t}/status?node_id={n}", None),
    ("get", "/nodes/agent/tasks/{t}/code?node_id={n}", None),
    ("post", "/nodes/agent/tasks/{t}/logs", {"node_id": "{n}", "logs": "forged\n"}),
    ("post", "/nodes/agent/tasks/{t}/report", {"node_id": "{n}", "status": "success"}),
])
def test_agent_cannot_touch_other_nodes_task(client, agents, db_session, method, path_tpl, body):
    from app.models import TaskInstance, TaskStatus
    n1 = agents["n1"]
    path = path_tpl.format(t=agents["task_id"], n=n1["id"])
    kwargs = {"headers": _bearer(n1["agent_token"])}
    if body is not None:
        kwargs["json"] = {k: (int(v.format(n=n1["id"])) if k == "node_id" else v) for k, v in body.items()}
    resp = client.request(method.upper(), f"{API}{path}", **kwargs)
    assert resp.status_code == 404, resp.text
    db_session.expire_all()
    assert db_session.get(TaskInstance, agents["task_id"]).status == TaskStatus.RUNNING


def test_agent_can_access_own_task(client, agents):
    n2 = agents["n2"]
    t = agents["task_id"]
    h = _bearer(n2["agent_token"])
    assert client.get(f"{API}/nodes/agent/tasks/{t}/status", params={"node_id": n2["id"]},
                      headers=h).status_code == 200
    code = client.get(f"{API}/nodes/agent/tasks/{t}/code", params={"node_id": n2["id"]}, headers=h)
    assert code.status_code == 200 and code.content[:2] == b"\x1f\x8b"
    assert client.post(f"{API}/nodes/agent/tasks/{t}/logs", json={"node_id": n2["id"], "logs": "ok\n"},
                       headers=h).status_code == 200


def test_agent_token_mismatch_is_401(client, agents):
    n1, n2 = agents["n1"], agents["n2"]
    # n1 的令牌冒充 n2
    resp = client.get(f"{API}/nodes/agent/tasks/{agents['task_id']}/status", params={"node_id": n2["id"]},
                      headers=_bearer(n1["agent_token"]))
    assert resp.status_code == 401
    resp = client.post(f"{API}/nodes/agent/heartbeat", json={"node_id": n1["id"], "token": ""},
                       headers=_bearer(""))
    assert resp.status_code == 401
    assert client.post(f"{API}/nodes/agent/register", json={"token": "x"},
                       headers=_bearer("wrong")).status_code == 401


def test_agent_register_with_valid_token(client, agents):
    n1 = agents["n1"]
    resp = client.post(f"{API}/nodes/agent/register", json={"token": "ignored"}, headers=_bearer(n1["agent_token"]))
    assert resp.status_code == 200 and resp.json()["node_id"] == n1["id"]


def test_rotate_agent_token(client, admin_token, user_token, agents):
    n1 = agents["n1"]
    assert client.post(f"{API}/nodes/{n1['id']}/agent-token/rotate", headers=auth(user_token)).status_code == 403
    resp = client.post(f"{API}/nodes/{n1['id']}/agent-token/rotate", headers=auth(admin_token))
    assert resp.status_code == 200
    new_token = resp.json()["agent_token"]
    assert new_token and new_token != n1["agent_token"]
    assert client.post(f"{API}/nodes/agent/register", json={"token": "x"},
                       headers=_bearer(n1["agent_token"])).status_code == 401
    assert client.post(f"{API}/nodes/agent/register", json={"token": "x"},
                       headers=_bearer(new_token)).status_code == 200


def test_non_admin_cannot_create_node(client, user_token):
    resp = client.post(f"{API}/nodes", json={"name": "x", "host": "h", "connect_type": "agent"},
                       headers=auth(user_token))
    assert resp.status_code == 403

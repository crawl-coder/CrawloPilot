"""V3 P2 统一运行入口（POST /runs、GET /runs、GET /runs/{id}）与 Agent v1 领取的端到端契约。

覆盖：服务器 / 标签 / 任意目标；v1 Agent 能领到新入口创建的运行（TestClient 创建 → 契约测试里的 Agent 领取）；
标签匹配；团队可见性与权限；排空 / 停用的服务器；LEGACY_EXECUTORS 关闭；旧入口转调；重试沿用目标；
调度 target；列表筛选与关联名称；详情字段与环境变量脱敏。
"""
import hashlib
import pytest

from conftest import API, auth
from app.core.config import settings
from app.core.permissions import TeamRole
from app.models import Node, NodeStatus, Server, TaskInstance, TaskStatus
from app.services import task_service

from test_agent_protocol_v1 import (  # noqa: F401  契约测试的 Agent 与 fixtures
    _claim_run, _get, _update, agent_factory, enroll_token, make_server,
)

S = TaskStatus


@pytest.fixture
def no_legacy_dispatch(monkeypatch):
    """v1 目标绝不能派发到旧执行器"""
    def boom(*a, **k):
        raise AssertionError("不应派发到旧执行器")
    for name in ("_dispatch_local", "_dispatch_ssh", "_dispatch_docker"):
        monkeypatch.setattr(task_service, name, boom)


@pytest.fixture
def coded_spider(make_spider, upload_dir):
    """coded_spider(project_id=None, token=None) -> spider dict（代码目录里有 proj/crawlo.cfg）"""
    def _make(project_id=None, token=None, **fields):
        spider = make_spider(project_id=project_id, token=token, max_concurrent=0, **fields)
        code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}" / "proj"
        code.mkdir(parents=True, exist_ok=True)
        (code / "crawlo.cfg").write_text("[settings]\ndefault = proj.settings\n")
        (code / "spiders.py").write_text("print('hi')\n")
        return spider
    return _make


def _post(client, token, **body):
    return client.post(f"{API}/runs", json=body, headers=auth(token))


# ---------------------------------------------------------------------------
# 创建 + 领取
# ---------------------------------------------------------------------------
def test_server_target_queued_and_claimed_by_v1_agent(client, admin_token, agent_factory, coded_spider,
                                                      no_legacy_dispatch):
    agent = agent_factory()
    spider = coded_spider()
    resp = _post(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                 settings={"LOG_LEVEL": "DEBUG", "CONCURRENCY": 4}, spider_args={"date": "2026-12-01"},
                 env={"FOO": "bar"}, timeout_seconds=120, resources={"memory": "1g", "cpus": 2})
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["status"] == "pending" and run["deploy_mode"] == "agent"
    assert run["server_id"] == agent.server_id and run["target"] == {"server_id": agent.server_id}
    assert run["node_id"] is None and run["trigger"] == "manual"
    assert run["timeout_seconds"] == 120 and run["memory_limit"] == "1g" and run["cpu_limit"] == 2.0
    assert run["revision"]["digest"] and run["server"]["name"]

    claimed = agent.claim()
    assert claimed.status_code == 200, claimed.text
    spec = claimed.json()["run"]
    assert spec["run_id"] == run["id"]
    assert spec["command"]["settings"]["LOG_LEVEL"] == "DEBUG"
    assert spec["command"]["settings"]["CONCURRENCY"] == "4"
    assert spec["command"]["spider_args"] == {"date": "2026-12-01"}
    assert spec["env"]["FOO"] == "bar" and spec["limits"]["timeout_s"] == 120
    assert spec["limits"]["memory"] == "1g"
    db_run = _get(TaskInstance, run["id"])
    assert db_run.claimed_at is not None and db_run.server_name == _get(Server, agent.server_id).name


def test_server_target_only_claimed_by_that_server(client, admin_token, agent_factory, coded_spider,
                                                   no_legacy_dispatch):
    a, b = agent_factory(), agent_factory()
    spider = coded_spider()
    rid = _post(client, admin_token, spider_id=spider["id"], target={"server_id": b.server_id}).json()["id"]
    assert a.claim().json()["run"] is None
    assert b.claim().json()["run"]["run_id"] == rid


def test_labels_target_matching(client, admin_token, agent_factory, coded_spider, no_legacy_dispatch):
    bj = agent_factory(labels={"region": "bj", "gpu": "no"})
    sh = agent_factory(labels={"region": "sh", "gpu": "yes"})
    spider = coded_spider()
    resp = _post(client, admin_token, spider_id=spider["id"], target={"labels": {"region": "sh", "gpu": "yes"}})
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["server_id"] is None and run["target"] == {"labels": {"region": "sh", "gpu": "yes"}}
    assert bj.claim().json()["run"] is None          # 标签不匹配
    spec = sh.claim().json()["run"]
    assert spec["run_id"] == run["id"]
    assert _get(TaskInstance, run["id"]).server_id == sh.server_id


def test_any_target_claimed_by_any_visible_server(client, admin_token, agent_factory, coded_spider, seed,
                                                  no_legacy_dispatch):
    other_team = agent_factory(team_id=seed["team_b"])   # 爬虫属于团队 A，团队 B 的服务器不领
    shared = agent_factory()
    spider = coded_spider()
    rid = _post(client, admin_token, spider_id=spider["id"], target={"any": True}).json()["id"]
    assert other_team.claim().json()["run"] is None
    assert shared.claim().json()["run"]["run_id"] == rid


@pytest.mark.parametrize("body,status", [
    ({}, 422),                                                          # 没有目标
    ({"target": {"server_id": 1, "any": True}}, 422),                    # 两种目标
    ({"target": {"any": "yes"}}, 422),
    ({"target": {"labels": {}}}, 422),
    ({"target": {"any": True}, "settings": {"bad key": 1}}, 422),
    ({"target": {"any": True}, "env": {"1X": "a"}}, 422),
    ({"target": {"any": True}, "timeout_seconds": -1}, 422),
    ({"target": {"any": True}, "resources": {"memory": "lots"}}, 422),
    ({"target": {"server_id": 999999}}, 404),
])
def test_validation(client, admin_token, coded_spider, body, status):
    spider = coded_spider()
    resp = _post(client, admin_token, spider_id=spider["id"], **body)
    assert resp.status_code == status, resp.text


def test_permissions_and_team_visibility(client, user_token, user2_token, make_member, make_server, coded_spider,
                                         seed, no_legacy_dispatch):
    spider = coded_spider(token=user_token)  # 团队 A
    own = make_server(team_id=seed["team_a"])
    foreign = make_server(team_id=seed["team_b"])
    shared = make_server()
    assert _post(client, user_token, spider_id=spider["id"], target={"server_id": own}).status_code == 201
    assert _post(client, user_token, spider_id=spider["id"], target={"server_id": shared}).status_code == 201
    # 别的团队的服务器：与不存在不可区分
    resp = _post(client, user_token, spider_id=spider["id"], target={"server_id": foreign})
    assert resp.status_code == 404 and resp.json()["detail"] == "服务器不存在"
    # 看不见爬虫：404；viewer：403
    assert _post(client, user2_token, spider_id=spider["id"], target={"any": True}).status_code == 404
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER)
    assert _post(client, viewer, spider_id=spider["id"], target={"any": True}).status_code == 403


@pytest.mark.parametrize("state", ["draining", "maintenance", "disabled"])
def test_inactive_server_rejected(client, admin_token, make_server, coded_spider, state):
    sid = make_server(admin_state=state)
    resp = _post(client, admin_token, spider_id=coded_spider()["id"], target={"server_id": sid})
    assert resp.status_code == 409 and state in resp.json()["detail"]


# ---------------------------------------------------------------------------
# 旧执行器与旧入口
# ---------------------------------------------------------------------------
@pytest.fixture
def legacy_agent_node(db_session):
    node = Node(name="legacy-agent", host="10.9.9.9", connect_type="agent", status=NodeStatus.ONLINE,
                agent_token_hash=hashlib.sha256(("t" * 32).encode()).hexdigest())
    db_session.add(node)
    db_session.commit()
    return node.id


def test_node_target_goes_to_legacy_executor(client, admin_token, coded_spider, legacy_agent_node, legacy_executors):
    spider = coded_spider()
    resp = _post(client, admin_token, spider_id=spider["id"], node_id=legacy_agent_node,
                 settings={"LOG_LEVEL": "INFO"}, spider_args={"k": "v w"})
    assert resp.status_code == 201, resp.text
    run = _get(TaskInstance, resp.json()["id"])
    assert run.node_id == legacy_agent_node and run.server_id is None and run.target is None
    # 旧执行器只认整串参数：结构化参数转成 -s / -a（shell 引用）
    assert run.legacy_args == "-s LOG_LEVEL=INFO -a 'k=v w'"


def test_legacy_executors_switch(client, admin_token, coded_spider, legacy_agent_node, monkeypatch,
                                 agent_factory, no_legacy_dispatch):
    monkeypatch.setattr(settings, "LEGACY_EXECUTORS", False)
    spider = coded_spider()
    resp = _post(client, admin_token, spider_id=spider["id"], node_id=legacy_agent_node)
    assert resp.status_code == 400 and "LEGACY_EXECUTORS" in resp.json()["detail"]
    resp = _post(client, admin_token, spider_id=spider["id"], target={"node_id": legacy_agent_node})
    assert resp.status_code == 400
    resp = client.post(f"{API}/spiders/{spider['id']}/run", json={"node_id": legacy_agent_node},
                       headers=auth(admin_token))
    assert resp.status_code == 400
    resp = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"]), "node_id": str(legacy_agent_node)},
                       headers=auth(admin_token))
    assert resp.status_code == 400
    # v1 目标不受影响
    agent = agent_factory()
    assert _post(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id}).status_code == 201


def test_old_entries_accept_target(client, admin_token, agent_factory, coded_spider, no_legacy_dispatch):
    agent = agent_factory()
    spider = coded_spider()
    resp = client.post(f"{API}/spiders/{spider['id']}/run",
                       json={"target": {"server_id": agent.server_id}, "settings": {"A": 1}},
                       headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == "agent" and resp.json()["server_id"] == agent.server_id
    resp = client.post(f"{API}/execution/tasks",
                       json={"spider_id": str(spider["id"]), "target": {"any": True}}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["deploy_mode"] == "agent" and resp.json()["target"] == {"any": True}
    ids = {_claim_run(agent)["run_id"] for _ in range(2)}  # 领到即确认，否则下一次领取会重发
    assert len(ids) == 2


def test_retry_keeps_v1_target(client, admin_token, agent_factory, coded_spider, no_legacy_dispatch):
    agent = agent_factory(labels={"pool": "x"})
    spider = coded_spider()
    run = _post(client, admin_token, spider_id=spider["id"], target={"labels": {"pool": "x"}},
                settings={"LOG_LEVEL": "DEBUG"}).json()
    _update(TaskInstance, run["id"], status=S.FAILED)
    resp = client.post(f"{API}/execution/tasks/{run['id']}/retry", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    new = _get(TaskInstance, resp.json()["task_id"])
    assert new.target == {"labels": {"pool": "x"}} and new.settings == {"LOG_LEVEL": "DEBUG"}
    assert new.trigger == "retry" and new.retry_of_run_id == run["id"] and new.attempt == 2
    assert new.node_id is None and new.server_id is None
    assert agent.claim().json()["run"]["run_id"] == new.id


def test_schedule_target_creates_v1_run(client, admin_token, agent_factory, coded_spider, no_legacy_dispatch):
    agent = agent_factory()
    spider = coded_spider()
    resp = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 3600,
        "target": {"server_id": agent.server_id}, "settings": {"LOG_LEVEL": "WARN"}, "enabled": False,
    }, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    sched = resp.json()
    assert sched["target"] == {"server_id": agent.server_id} and sched["server_id"] == agent.server_id
    assert sched["settings"] == {"LOG_LEVEL": "WARN"} and sched["node_id"] is None
    resp = client.post(f"{API}/schedules/{sched['id']}/run-now", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    run = _get(TaskInstance, resp.json()["task_id"])
    assert run.server_id == agent.server_id and run.trigger == "schedule" and run.schedule_id == sched["id"]
    assert run.settings == {"LOG_LEVEL": "WARN"}
    assert agent.claim().json()["run"]["run_id"] == run.id
    # 改成任意目标；清空 target 回到本地 / 节点
    resp = client.put(f"{API}/schedules/{sched['id']}", json={"target": {"any": True}}, headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["target"] == {"any": True} and resp.json()["server_id"] is None


def test_schedule_target_foreign_server_rejected(client, user_token, make_server, coded_spider, seed):
    spider = coded_spider(token=user_token)
    foreign = make_server(team_id=seed["team_b"])
    resp = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 3600,
        "target": {"server_id": foreign}, "enabled": False}, headers=auth(user_token))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 列表与详情
# ---------------------------------------------------------------------------
def test_list_filters_and_names(client, admin_token, user2_token, agent_factory, coded_spider, no_legacy_dispatch):
    agent = agent_factory()
    s1, s2 = coded_spider(), coded_spider()
    r1 = _post(client, admin_token, spider_id=s1["id"], target={"server_id": agent.server_id}).json()["id"]
    r2 = _post(client, admin_token, spider_id=s2["id"], target={"any": True}).json()["id"]
    _update(TaskInstance, r2, status=S.SUCCESS)

    data = client.get(f"{API}/runs", headers=auth(admin_token)).json()
    assert data["total"] == 2 and [i["id"] for i in data["items"]] == [r2, r1]
    item = next(i for i in data["items"] if i["id"] == r1)
    assert item["spider_name"] == s1["name"] and item["project_name"] and item["server_name"]

    def ids(**params):
        resp = client.get(f"{API}/runs", params=params, headers=auth(admin_token))
        assert resp.status_code == 200, resp.text
        return [i["id"] for i in resp.json()["items"]]
    assert ids(server_id=agent.server_id) == [r1]
    assert ids(spider_id=s2["id"]) == [r2]
    assert ids(project_id=s1["project_id"]) == [r1]
    assert ids(status="success") == [r2]
    assert ids(status="pending,success") == [r2, r1]
    assert ids(trigger="manual") == [r2, r1]
    assert ids(created_from="2000-01-01T00:00:00", created_to="2000-01-02T00:00:00") == []
    assert client.get(f"{API}/runs", params={"status": "nope"}, headers=auth(admin_token)).status_code == 422
    # 别的团队看不到
    assert client.get(f"{API}/runs", headers=auth(user2_token)).json()["total"] == 0
    assert client.get(f"{API}/runs/{r1}", headers=auth(user2_token)).status_code == 404


def test_detail_fields(client, admin_token, agent_factory, coded_spider, no_legacy_dispatch):
    agent = agent_factory()
    spider = coded_spider()
    rid = _post(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                env={"API_TOKEN": "s3cret", "REGION": "bj"}).json()["id"]
    _update(TaskInstance, rid, stats={"item_count": 3}, finish_reason="finished", status=S.SUCCESS)
    data = client.get(f"{API}/runs/{rid}", headers=auth(admin_token)).json()
    assert data["stats"] == {"item_count": 3} and data["finish_reason"] == "finished"
    assert data["attempt"] == 1 and data["revision"]["seq"] >= 1
    assert data["server"]["id"] == agent.server_id and data["server"]["agent_state"] == "online"
    assert data["env"] == {"API_TOKEN": "******", "REGION": "bj"}
    assert data["workers"][0]["server_id"] == agent.server_id
    # 旧接口的任务列表也带上服务器
    item = client.get(f"{API}/execution/tasks", params={"server_id": agent.server_id},
                      headers=auth(admin_token)).json()["items"][0]
    assert item["server_id"] == agent.server_id and item["server_name"] and item["target"]


def test_contract_target_matches():
    """agent_v1.target_matches（领取规则的标签部分）"""
    from app.services.agent_v1 import target_matches
    srv = Server(name="x", host="h", labels={"region": "sh", "n": "1"})
    run = lambda t: TaskInstance(target=t)  # noqa: E731
    assert target_matches(srv, run(None)) and target_matches(srv, run({"any": True}))
    assert target_matches(srv, run({"server_id": 9}))  # 由 candidate_filter 的 server_id 条件保证
    assert target_matches(srv, run({"labels": {"region": "sh"}}))
    assert target_matches(srv, run({"labels": {"n": 1}}))  # 值按字符串比较
    assert not target_matches(srv, run({"labels": {"region": "bj"}}))
    assert not target_matches(srv, run({"labels": {"gpu": "yes"}}))
    assert not target_matches(Server(name="y", host="h", labels=None), run({"labels": {"region": "sh"}}))

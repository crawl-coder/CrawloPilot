"""V3 P5 治理与收尾：platform:* 权限码收窄、旧执行器默认关闭、调度自动暂停、升级待办。"""
import pytest

from app.core.config import settings
from app.core.permissions import Principal, TeamRole
from app.models import (
    AlertChannel, AlertRule, AlertRuleChannel, AuditLog, ClusterConnection, GitCredential, Node, NodeStatus,
    Project, Schedule, ScheduleFire, ScheduleType, Server, Team, User,
)
from app.services import governance, task_service
from conftest import API, auth, fast_hash


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _server(db, name, *, agent=True, team_id=None, labels=None, is_local=False):
    s = Server(name=name, host=f"{name}.example", team_id=team_id, labels=labels, is_local=is_local,
               token_hash=("h" * 64 if agent else None), token_prefix=(name[:12] if agent else None),
               agent_state="online" if agent else "never_enrolled")
    db.add(s)
    db.commit()
    return s


def _schedule(db, project_id, team_id, *, target=None, node_id=None, name=None, enabled=True):
    s = Schedule(project_id=project_id, team_id=team_id, spider_name="s", name=name,
                 schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", target=target, node_id=node_id,
                 enabled=enabled)
    db.add(s)
    db.commit()
    return s


def _project(db, team_id, name="p"):
    p = Project(name=name, team_id=team_id)
    db.add(p)
    db.commit()
    return p


def _names(body):
    rows = body["items"] if isinstance(body, dict) else body
    return {r["name"] for r in rows}


def _token(client, user_token, **body):
    resp = client.post(f"{API}/auth/me/tokens", json={"name": "t", **body}, headers=auth(user_token))
    assert resp.status_code == 201, resp.text
    return resp.json()["token"]


@pytest.fixture
def coded_spider(make_spider, upload_dir):
    def _make(**fields):
        spider = make_spider(max_concurrent=0, **fields)
        code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}" / "proj"
        code.mkdir(parents=True, exist_ok=True)
        (code / "crawlo.cfg").write_text("[settings]\ndefault = proj.settings\n")
        (code / "spiders.py").write_text("print('hi')\n")
        return spider
    return _make


# ---------------------------------------------------------------------------
# 1. platform:* 收窄
# ---------------------------------------------------------------------------
def test_team_owner_cannot_touch_platform_resources(client, make_member, admin_token, seed):
    _, owner = make_member(seed["team_a"], TeamRole.OWNER, username="owner-a")
    h = auth(owner)
    assert client.get(f"{API}/users", headers=h).status_code == 403
    assert client.get(f"{API}/tokens", headers=h).status_code == 403
    assert client.post(f"{API}/servers", json={"name": "x", "host": "x"}, headers=h).status_code == 403
    assert client.post(f"{API}/teams", json={"name": "new"}, headers=h).status_code == 403
    assert client.get(f"{API}/monitoring/health/detail", headers=h).status_code == 403
    assert client.post(f"{API}/git-credentials", json={
        "name": "plat", "scope": "platform", "auth_type": "password", "password": "p", "host": "github.com",
    }, headers=h).status_code == 403
    assert client.post(f"{API}/cluster-connections", json={
        "name": "plat", "redis_url": "redis://r:6379/0"}, headers=h).status_code == 403
    # 团队内资源按团队权限：owner 可在本团队建团队级凭据与集群连接
    assert client.post(f"{API}/git-credentials", json={
        "name": "team-cred", "scope": "team", "team_id": seed["team_a"], "auth_type": "password",
        "password": "p", "host": "github.com"}, headers=h).status_code == 201
    assert client.post(f"{API}/cluster-connections", json={
        "name": "team-conn", "team_id": seed["team_a"], "redis_url": "redis://r:6379/0"},
        headers=h).status_code == 201
    # 平台管理员照常
    assert client.get(f"{API}/users", headers=auth(admin_token)).status_code == 200
    assert client.post(f"{API}/teams", json={"name": "new"}, headers=auth(admin_token)).status_code == 201


def test_team_members_by_role(client, make_member, seed):
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER, username="viewer-a")
    _, dev = make_member(seed["team_a"], TeamRole.DEVELOPER, username="dev-a")
    body = {"name": "c1", "scope": "team", "team_id": seed["team_a"], "auth_type": "password",
            "password": "p", "host": "github.com"}
    assert client.post(f"{API}/git-credentials", json=body, headers=auth(viewer)).status_code == 403
    assert client.post(f"{API}/git-credentials", json=body, headers=auth(dev)).status_code == 403  # 需 maintainer
    assert client.get(f"{API}/git-credentials", headers=auth(viewer)).status_code == 200
    # 成员管理：developer 不能加人
    assert client.post(f"{API}/teams/{seed['team_a']}/members", json={"user_id": seed["bob"]},
                       headers=auth(dev)).status_code == 403


def test_platform_codes_follow_token_scopes(client, admin_token, db_session, seed):
    """平台管理员的 API Token 作用域不含 platform:* 时，不再拥有平台级可见性（旧代码直接判 is_superuser）"""
    team_c = Team(name="团队C", slug="team-c")
    db_session.add(team_c)
    db_session.commit()
    _server(db_session, "srv-c", team_id=team_c.id)
    _server(db_session, "srv-shared")

    full = auth(admin_token)
    assert {t["name"] for t in client.get(f"{API}/teams", headers=full).json()} >= {"团队A", "团队B", "团队C"}
    assert _names(client.get(f"{API}/servers", headers=full).json()) >= {"srv-c", "srv-shared"}

    scoped = auth(_token(client, admin_token, scopes=["team:read", "node:read"]))
    names = {t["name"] for t in client.get(f"{API}/teams", headers=scoped).json()}
    assert "团队C" not in names and {"团队A", "团队B"} <= names   # 只剩自己所在的团队
    servers = _names(client.get(f"{API}/servers", headers=scoped).json())
    assert "srv-shared" in servers and "srv-c" not in servers

    # 平台级集群连接：作用域不含 platform:credentials 时看不到
    from app.core.crypto import encrypt_text
    db_session.add(ClusterConnection(name="plat", team_id=None, redis_url_enc=encrypt_text("redis://r:6379/0")))
    db_session.commit()
    assert any(c["name"] == "plat" for c in client.get(f"{API}/cluster-connections", headers=full).json())
    cc_scoped = auth(_token(client, admin_token, scopes=["credential:read"]))
    assert not any(c["name"] == "plat" for c in client.get(f"{API}/cluster-connections", headers=cc_scoped).json())


def test_local_execution_requires_platform_system(db_session, seed):
    class _Tok:
        def __init__(self, scopes):
            self.scopes, self.team_id, self.id = scopes, None, 1

    admin = db_session.get(User, seed["admin"])
    task_service.check_local_execution_allowed(Principal(admin, db=db_session))
    with pytest.raises(ValueError):
        task_service.check_local_execution_allowed(
            Principal(admin, token=_Tok(["task:run", "spider:read"]), db=db_session))
    task_service.check_local_execution_allowed(Principal(admin, token=_Tok(["platform:system"]), db=db_session))
    with pytest.raises(ValueError):
        task_service.check_local_execution_allowed(db_session.get(User, seed["alice"]))


# ---------------------------------------------------------------------------
# 2. 旧执行器默认关闭
# ---------------------------------------------------------------------------
def test_legacy_executors_default_off():
    from app.core.config import Settings
    assert Settings.model_fields["LEGACY_EXECUTORS"].default is False
    assert settings.LEGACY_EXECUTORS is False


def test_legacy_node_targets_rejected_with_hint(client, admin_token, coded_spider, db_session):
    srv = _server(db_session, "old-box", agent=False)
    node = Node(name="legacy-ssh", host="10.0.0.9", connect_type="ssh", status=NodeStatus.ONLINE,
                server_id=srv.id)
    db_session.add(node)
    db_session.commit()
    spider = coded_spider()
    h = auth(admin_token)
    for url, body in ((f"{API}/runs", {"spider_id": spider["id"], "node_id": node.id}),
                      (f"{API}/runs", {"spider_id": spider["id"], "target": {"node_id": node.id}}),
                      (f"{API}/spiders/{spider['id']}/run", {"node_id": node.id}),
                      (f"{API}/execution/tasks", {"spider_id": str(spider["id"]), "node_id": str(node.id)})):
        resp = client.post(url, json=body, headers=h)
        assert resp.status_code == 400, (url, resp.text)
        detail = resp.json()["detail"]
        assert "旧执行器已关闭" in detail and "Agent v1" in detail and "LEGACY_EXECUTORS=true" in detail
        assert "old-box" in detail
    # 新建旧节点、调度改用旧节点目标也拒绝
    assert client.post(f"{API}/nodes", json={"name": "n2", "host": "h", "connect_type": "ssh"},
                       headers=h).status_code == 400
    resp = client.post(f"{API}/schedules", json={"spider_id": spider["id"], "cron_expr": "0 * * * *",
                                                 "node_id": node.id}, headers=h)
    assert resp.status_code == 400 and "旧执行器已关闭" in resp.json()["detail"]


def test_local_execution_unaffected_by_legacy_switch(client, admin_token, coded_spider, monkeypatch):
    """本地执行（不选目标）只看 LOCAL_EXECUTOR_ENABLED + platform:system，与 LEGACY_EXECUTORS 无关"""
    calls = []

    def fake_dispatch(spider, task, *a, **k):
        calls.append(task.id)
        return {"message": "ok", "task_id": task.id, "mode": "local"}
    monkeypatch.setattr(task_service, "_dispatch_local", fake_dispatch)
    spider = coded_spider()
    resp = client.post(f"{API}/spiders/{spider['id']}/run", json={}, headers=auth(admin_token))
    assert resp.status_code in (200, 201), resp.text
    assert calls, "应走本地执行器"


# ---------------------------------------------------------------------------
# 3. 调度自动暂停
# ---------------------------------------------------------------------------
@pytest.fixture
def sched_env(db_session, seed):
    p = _project(db_session, seed["team_a"])
    return {"project": p, "team": seed["team_a"]}


def test_auto_pause_rules(db_session, sched_env, seed):
    pid, tid = sched_env["project"].id, sched_env["team"]
    with_agent = _server(db_session, "with-agent", labels={"gpu": "1"})
    without = _server(db_session, "no-agent", agent=False, labels={"zone": "x"})
    other_team = _server(db_session, "other-team", team_id=seed["team_b"], labels={"zone": "x"})
    node = Node(name="legacy", host="h", connect_type="ssh", status=NodeStatus.ONLINE)
    db_session.add(node)
    db_session.commit()

    keep = {
        "server_ok": _schedule(db_session, pid, tid, target={"server_id": with_agent.id}),
        "labels_ok": _schedule(db_session, pid, tid, target={"labels": {"gpu": "1"}}),
        "any_ok": _schedule(db_session, pid, tid, target={"any": True}),
        "local": _schedule(db_session, pid, tid),
        "disabled": _schedule(db_session, pid, tid, target={"server_id": without.id}, enabled=False),
    }
    pause = {
        "server_no_agent": _schedule(db_session, pid, tid, target={"server_id": without.id}),
        "server_missing": _schedule(db_session, pid, tid, target={"server_id": 99999}),
        # 标签只匹配到没有 Agent 的服务器 / 别的团队的服务器 → 暂停
        "labels_none": _schedule(db_session, pid, tid, target={"labels": {"zone": "x"}}),
        "legacy_node": _schedule(db_session, pid, tid, node_id=node.id),
    }
    assert other_team.id
    paused = governance.pause_schedules_without_agent(db_session)
    assert {p["schedule_id"] for p in paused} == {s.id for s in pause.values()}
    db_session.expire_all()
    for s in keep.values():
        assert db_session.get(Schedule, s.id).paused_reason is None
    for s in pause.values():
        row = db_session.get(Schedule, s.id)
        assert row.enabled is False and row.paused_reason and row.paused_at and row.next_fire_at is None
    fires = db_session.query(ScheduleFire).filter(ScheduleFire.outcome == "paused_no_agent").all()
    assert len(fires) == len(pause)
    audits = db_session.query(AuditLog).filter(AuditLog.action == "schedule.auto_pause").all()
    assert len(audits) == len(pause) and {a.actor_type for a in audits} == {"system"}
    assert {a.team_id for a in audits} == {tid}
    # 幂等：已暂停的不再处理
    assert governance.pause_schedules_without_agent(db_session) == []


def test_any_target_paused_only_without_any_agent_server(db_session, sched_env):
    pid, tid = sched_env["project"].id, sched_env["team"]
    _server(db_session, "local-box", is_local=True)  # 本机服务器不参与任意 / 标签匹配
    s = _schedule(db_session, pid, tid, target={"any": True})
    assert [p["schedule_id"] for p in governance.pause_schedules_without_agent(db_session)] == [s.id]


def test_no_pause_when_legacy_enabled(db_session, sched_env, legacy_executors):
    node = Node(name="legacy", host="h", connect_type="ssh", status=NodeStatus.ONLINE)
    db_session.add(node)
    db_session.commit()
    _schedule(db_session, sched_env["project"].id, sched_env["team"], node_id=node.id)
    assert governance.pause_schedules_without_agent(db_session) == []


def test_reenable_paused_schedule(client, admin_token, db_session, coded_spider, seed):
    spider = coded_spider()
    srv = _server(db_session, "pending-box", agent=False)
    resp = client.post(f"{API}/schedules", json={"spider_id": spider["id"], "cron_expr": "0 * * * *",
                                                 "target": {"server_id": srv.id}}, headers=auth(admin_token))
    assert resp.status_code in (200, 201), resp.text
    sid = resp.json()["id"]
    governance.pause_schedules_without_agent(db_session)
    body = client.get(f"{API}/schedules/{sid}", headers=auth(admin_token)).json()
    assert body["enabled"] is False and "没有安装 Agent v1" in body["paused_reason"]

    resp = client.post(f"{API}/schedules/{sid}/enable", headers=auth(admin_token))
    assert resp.status_code == 409 and "pending-box" in resp.json()["detail"]

    srv = db_session.get(Server, srv.id)
    srv.token_hash = "z" * 64
    db_session.commit()
    resp = client.post(f"{API}/schedules/{sid}/enable", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is True and resp.json()["paused_reason"] is None


# ---------------------------------------------------------------------------
# 4. 升级待办
# ---------------------------------------------------------------------------
@pytest.fixture
def todo_data(db_session, seed):
    pa = _project(db_session, seed["team_a"], name="pa-norev")
    pb = _project(db_session, seed["team_b"], name="pb-norev")
    sa_ = _schedule(db_session, pa.id, seed["team_a"], name="sa")
    sb = _schedule(db_session, pb.id, seed["team_b"], name="sb")
    for s in (sa_, sb):
        s.enabled, s.paused_reason = False, "目标服务器 x 没有安装 Agent v1"
    _server(db_session, "shared-no-agent", agent=False)
    _server(db_session, "a-no-agent", agent=False, team_id=seed["team_a"])
    _server(db_session, "a-agent", team_id=seed["team_a"])
    db_session.add(Node(name="legacy-n", host="h", connect_type="ssh", status=NodeStatus.ONLINE))
    db_session.add_all([
        GitCredential(name="plat-nohost", scope="platform", auth_type="password", host=None),
        GitCredential(name="a-nohost", scope="team", team_id=seed["team_a"], auth_type="password", host=""),
        GitCredential(name="b-nohost", scope="team", team_id=seed["team_b"], auth_type="password", host=None),
        GitCredential(name="a-host", scope="team", team_id=seed["team_a"], auth_type="password", host="github.com"),
    ])
    ch = AlertChannel(name="ch", channel_type="dingtalk", team_id=seed["team_a"])
    db_session.add(ch)
    db_session.flush()
    bound = AlertRule(name="a-bound", rule_type="task_failed", team_id=seed["team_a"], enabled=True)
    db_session.add_all([
        bound,
        AlertRule(name="a-unbound", rule_type="task_failed", team_id=seed["team_a"], enabled=True),
        AlertRule(name="a-disabled", rule_type="task_failed", team_id=seed["team_a"], enabled=False),
        AlertRule(name="plat-unbound", rule_type="task_failed", team_id=None, enabled=True),
    ])
    db_session.flush()
    db_session.add(AlertRuleChannel(rule_id=bound.id, channel_id=ch.id))
    carol = User(username="carol", email="carol@example.com", password_hash=fast_hash("carol-pass-1"),
                 must_change_password=True)
    db_session.add(carol)
    db_session.commit()


def _by_key(body):
    return {i["key"]: i for i in body["items"]}


def test_todos_platform_view(client, admin_token, todo_data, db_session, seed):
    # 平台管理员用弱口令 → 计入
    admin = db_session.get(User, seed["admin"])
    admin.password_hash = fast_hash("admin123")
    db_session.commit()
    body = client.get(f"{API}/governance/todos", headers=auth(admin_token)).json()
    assert body["scope"] == "platform" and body["legacy_executors"] is False
    items = _by_key(body)
    assert {i["name"] for i in items["paused_schedules"]["items"]} == {"sa", "sb"}
    srv = items["servers_without_agent"]
    assert {(i["kind"], i["name"]) for i in srv["items"]} == {
        ("server", "shared-no-agent"), ("server", "a-no-agent"), ("node", "legacy-n")}
    assert {i["name"] for i in items["credentials_without_host"]["items"]} == {"plat-nohost", "a-nohost", "b-nohost"}
    assert {i["name"] for i in items["alert_rules_without_channel"]["items"]} == {"a-unbound", "plat-unbound"}
    assert {i["name"] for i in items["projects_without_revision"]["items"]} >= {"pa-norev", "pb-norev"}
    users = items["user_passwords"]
    assert users["items"] == [] and users["must_change_password"] == 1 and users["weak_password_admins"] == 1
    assert body["total"] == sum(i["count"] for i in body["items"])
    for item in body["items"]:
        assert item["count"] == (len(item["items"]) if item["key"] != "user_passwords" else item["count"])
        for row in item["items"]:
            assert {"id", "name", "team_id", "suggestion"} <= set(row)


def test_todos_team_view_for_maintainer(client, user_token, todo_data, seed):
    """alice 是团队 A 的 maintainer：只看团队 A，不含平台级资源与用户计数"""
    body = client.get(f"{API}/governance/todos", headers=auth(user_token)).json()
    assert body["scope"] == "team" and body["team_ids"] == [seed["team_a"]]
    items = _by_key(body)
    assert "user_passwords" not in items
    assert [i["name"] for i in items["paused_schedules"]["items"]] == ["sa"]
    assert [i["name"] for i in items["servers_without_agent"]["items"]] == ["a-no-agent"]
    assert [i["name"] for i in items["credentials_without_host"]["items"]] == ["a-nohost"]
    assert [i["name"] for i in items["alert_rules_without_channel"]["items"]] == ["a-unbound"]
    assert {i["name"] for i in items["projects_without_revision"]["items"]} == {"pa-norev"}
    # 别的团队 404；平台管理员可按团队过滤
    assert client.get(f"{API}/governance/todos", params={"team_id": seed["team_b"]},
                      headers=auth(user_token)).status_code == 404


def test_todos_permissions(client, make_member, admin_token, todo_data, seed):
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER, username="v-a")
    _, dev = make_member(seed["team_a"], TeamRole.DEVELOPER, username="d-a")
    _, nobody = make_member(None, None, username="nobody")
    for tok in (viewer, dev, nobody):
        assert client.get(f"{API}/governance/todos", headers=auth(tok)).status_code == 403
    assert client.get(f"{API}/governance/todos", params={"team_id": seed["team_a"]},
                      headers=auth(viewer)).status_code == 404
    body = client.get(f"{API}/governance/todos", params={"team_id": seed["team_b"]},
                      headers=auth(admin_token)).json()
    assert body["scope"] == "team" and [i["name"] for i in _by_key(body)["paused_schedules"]["items"]] == ["sb"]

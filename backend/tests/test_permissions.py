"""V3 P1 越权矩阵：按团队角色校验（viewer 只读、developer 可运行不可删、maintainer 可删、跨团队 404、平台管理员全部）。

权限码与角色预设见 app/core/permissions.py。"""
import pytest

from app.core.permissions import (
    DEVELOPER_PERMS, MAINTAINER_PERMS, OWNER_PERMS, Perm, Principal, ROLE_RANK, TeamRole, VIEWER_PERMS,
    normalize_scopes,
)
from conftest import API, auth


# ---------------------------- 权限预设本身 ----------------------------

def test_role_presets_are_nested():
    assert VIEWER_PERMS < DEVELOPER_PERMS < MAINTAINER_PERMS < OWNER_PERMS
    assert all(p.endswith(":read") for p in VIEWER_PERMS)
    assert Perm.TASK_RUN in DEVELOPER_PERMS and Perm.TASK_DELETE not in DEVELOPER_PERMS
    assert Perm.SPIDER_DELETE in MAINTAINER_PERMS and Perm.AUDIT_READ in MAINTAINER_PERMS
    assert Perm.TEAM_WRITE in OWNER_PERMS and Perm.TEAM_WRITE not in MAINTAINER_PERMS
    assert not any(p.startswith("platform:") for p in OWNER_PERMS)


def test_normalize_scopes():
    assert normalize_scopes(["project:read", "spider:*", "project:read", " "]) == ["project:read", "spider:*"]
    with pytest.raises(ValueError):
        normalize_scopes(["project:everything"])
    with pytest.raises(ValueError):
        normalize_scopes(["nope:*"])


class _FakeUser:
    def __init__(self, superuser=False):
        self.id = 1
        self.is_superuser = superuser


class _FakeToken:
    def __init__(self, scopes=None, team_id=None):
        self.id = 9
        self.scopes = scopes
        self.team_id = team_id


def _principal(user, memberships, token=None):
    p = Principal(user, token=token)
    p._memberships = {k: TeamRole(v) for k, v in memberships.items()}
    return p


def test_principal_permissions_and_scopes():
    p = _principal(_FakeUser(), {1: "developer", 2: "viewer"})
    assert p.has(Perm.TASK_RUN, 1) and not p.has(Perm.TASK_RUN, 2) and not p.has(Perm.TASK_RUN, 3)
    assert p.has(Perm.TASK_RUN)                       # 任意团队
    assert p.team_ids_with(Perm.SPIDER_READ) == {1, 2}
    assert not p.has(Perm.PLATFORM_USERS)

    scoped = _principal(_FakeUser(), {1: "maintainer"}, _FakeToken(scopes=["spider:*"]))
    assert scoped.has(Perm.SPIDER_DELETE, 1)
    assert not scoped.has(Perm.PROJECT_READ, 1)       # 用户有，但不在作用域里

    admin = _principal(_FakeUser(superuser=True), {})
    assert admin.has(Perm.TEAM_WRITE, 42) and admin.has(Perm.PLATFORM_USERS)
    assert admin.team_ids_with(Perm.PROJECT_READ) is None

    admin_metrics = _principal(_FakeUser(superuser=True), {}, _FakeToken(scopes=["metrics:read"]))
    assert admin_metrics.has(Perm.METRICS_READ) and not admin_metrics.has(Perm.PLATFORM_USERS)
    assert admin_metrics.team_ids_with(Perm.PROJECT_READ) == set()

    team_bound = _principal(_FakeUser(superuser=True), {}, _FakeToken(team_id=5))
    assert not team_bound.is_superuser
    assert team_bound.has(Perm.PROJECT_DELETE, 5) and not team_bound.has(Perm.PROJECT_READ, 6)
    assert not team_bound.has(Perm.PLATFORM_USERS)


# ---------------------------- 接口矩阵 ----------------------------

@pytest.fixture
def team_a_world(make_project, make_spider, db_session, seed, upload_dir):
    """团队 A 的项目 / 两个爬虫 / 调度 / 任务 / 代码目录（由平台管理员创建）"""
    from app.models import Schedule, ScheduleType, TaskInstance, TaskStatus, DeployMode

    project = make_project(name="a-project", team_id=seed["team_a"])
    spider = make_spider(project_id=project["id"], name="a-spider")
    victim = make_spider(project_id=project["id"], name="a-victim")
    code_dir = upload_dir / f"project_{project['id']}" / f"spider_{spider['id']}"
    code_dir.mkdir(parents=True)
    (code_dir / "run.py").write_text("print('a')\n")

    sched = Schedule(
        name="a-sched", project_id=project["id"], team_id=seed["team_a"], spider_id=spider["id"],
        spider_name="a-spider", schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=False,
    )
    db_session.add(sched)
    db_session.flush()
    task = TaskInstance(spider_id=spider["id"], spider_name="a-spider", schedule_id=sched.id,
                        status=TaskStatus.SUCCESS, deploy_mode=DeployMode.LOCAL)
    db_session.add(task)
    db_session.commit()
    return {"project": project["id"], "spider": spider["id"], "victim": victim["id"],
            "schedule": sched.id, "task": task.id, "team": seed["team_a"]}


def _matrix(w):
    """(说明, 方法, 路径, 请求体, 最低角色)。按顺序执行，删除类放在最后。"""
    p, s, v, sc, t, team = w["project"], w["spider"], w["victim"], w["schedule"], w["task"], w["team"]
    V, D, M = TeamRole.VIEWER, TeamRole.DEVELOPER, TeamRole.MAINTAINER
    return [
        ("查看项目", "get", f"/projects/{p}", None, V),
        ("查看爬虫", "get", f"/spiders/{s}", None, V),
        ("查看文件", "get", f"/spiders/{s}/files/content?path=run.py", None, V),
        ("查看 Git 状态", "get", f"/spiders/{s}/git/status", None, V),
        ("查看任务", "get", f"/execution/tasks/{t}", None, V),
        ("查看日志", "get", f"/execution/tasks/{t}/logs", None, V),
        ("查看调度", "get", f"/schedules/{sc}", None, V),
        ("调度历史", "get", f"/schedules/{sc}/history", None, V),
        ("改爬虫设置", "put", f"/spiders/{s}", {"description": "x"}, D),
        ("运行爬虫", "post", f"/spiders/{s}/run", {}, D),
        ("停止爬虫", "post", f"/spiders/{s}/stop", None, D),
        ("新建任务", "post", "/execution/tasks", {"spider_id": str(s)}, D),
        ("重试任务", "post", f"/execution/tasks/{t}/retry", None, D),
        ("停止任务", "post", f"/execution/tasks/{t}/stop", None, D),
        ("新建调度", "post", "/schedules", {"spider_id": s, "cron_expr": "0 * * * *", "enabled": False}, D),
        ("改调度", "put", f"/schedules/{sc}", {"description": "x"}, D),
        ("启用调度", "post", f"/schedules/{sc}/enable", None, D),
        ("停用调度", "post", f"/schedules/{sc}/disable", None, D),
        ("立即执行", "post", f"/schedules/{sc}/run-now", None, D),
        ("新建项目", "post", "/projects", {"name": "new-project", "team_id": team}, M),
        ("改项目", "put", f"/projects/{p}", {"description": "x"}, M),
        ("新建爬虫", "post", "/spiders", {"name": "new-spider", "project_id": p}, M),
        ("删除任务", "delete", f"/execution/tasks/{t}", None, M),
        ("删除调度", "delete", f"/schedules/{sc}", None, D),
        ("删除爬虫", "delete", f"/spiders/{v}", None, M),
        ("删除项目", "delete", f"/projects/{p}", None, M),
    ]


def _call(client, method, path, body, token):
    kwargs = {"headers": auth(token)}
    if body is not None:
        kwargs["json"] = body
    return client.request(method.upper(), f"{API}{path}", **kwargs)


def _run_matrix(client, world, token, role):
    failures = []
    for label, method, path, body, minimum in _matrix(world):
        resp = _call(client, method, path, body, token)
        allowed = role is None or ROLE_RANK[role] >= ROLE_RANK[minimum]
        if allowed:
            ok = resp.status_code not in (401, 403, 404) and resp.status_code < 500
        else:
            ok = resp.status_code == 403
        if not ok:
            failures.append(f"[{label}] {method.upper()} {path} -> {resp.status_code} {resp.text[:120]}")
    return failures


@pytest.mark.parametrize("role", [TeamRole.VIEWER, TeamRole.DEVELOPER, TeamRole.MAINTAINER, TeamRole.OWNER])
def test_role_matrix(client, team_a_world, make_member, seed, role):
    _, token = make_member(seed["team_a"], role)
    failures = _run_matrix(client, team_a_world, token, role)
    assert not failures, "\n".join(failures)


def test_superuser_can_do_everything(client, team_a_world, admin_token, db_session, seed):
    """平台管理员即使不是团队成员也拥有全部权限"""
    from app.models import TeamMember
    db_session.query(TeamMember).filter(TeamMember.user_id == seed["admin"]).delete()
    db_session.commit()
    failures = _run_matrix(client, team_a_world, admin_token, None)
    assert not failures, "\n".join(failures)


def test_other_team_member_gets_404_everywhere(client, team_a_world, user2_token):
    """bob（团队 B 的 maintainer）对团队 A 的每个按 ID 接口都是 404（与不存在不可区分）"""
    failures = []
    for label, method, path, body, _ in _matrix(team_a_world):
        if path in ("/projects", "/schedules", "/spiders", "/execution/tasks"):
            continue   # 创建类接口的 404 来自引用的项目 / 爬虫，单独断言
        resp = _call(client, method, path, body, user2_token)
        if resp.status_code != 404:
            failures.append(f"[{label}] {method.upper()} {path} -> {resp.status_code}")
    assert not failures, "\n".join(failures)
    w = team_a_world
    assert _call(client, "post", "/spiders", {"name": "x", "project_id": w["project"]}, user2_token).status_code == 404
    assert _call(client, "post", "/execution/tasks", {"spider_id": str(w["spider"])}, user2_token).status_code == 404
    assert _call(client, "post", "/schedules", {"spider_id": w["spider"], "cron_expr": "0 * * * *",
                                                "enabled": False}, user2_token).status_code == 404
    assert _call(client, "post", "/projects", {"name": "x", "team_id": w["team"]}, user2_token).status_code == 404


def test_viewer_lists_are_read_only_but_visible(client, team_a_world, make_member, seed):
    _, token = make_member(seed["team_a"], TeamRole.VIEWER)
    h = auth(token)
    assert [p["id"] for p in client.get(f"{API}/projects", headers=h).json()["items"]] == [team_a_world["project"]]
    assert {s["id"] for s in client.get(f"{API}/spiders", headers=h).json()["items"]} == \
        {team_a_world["spider"], team_a_world["victim"]}
    assert [t["id"] for t in client.get(f"{API}/execution/tasks", headers=h).json()["items"]] == [team_a_world["task"]]
    assert [s["id"] for s in client.get(f"{API}/schedules", headers=h).json()] == [team_a_world["schedule"]]
    # team_id 筛选
    assert client.get(f"{API}/projects", params={"team_id": seed["team_b"]}, headers=h).json()["total"] == 0


def test_member_of_archived_team_loses_access(client, team_a_world, make_member, db_session, seed):
    from app.core.time_utils import cn_now
    from app.models import Team
    _, token = make_member(seed["team_a"], TeamRole.MAINTAINER)
    db_session.query(Team).filter(Team.id == seed["team_a"]).update({"archived_at": cn_now()})
    db_session.commit()
    assert client.get(f"{API}/projects/{team_a_world['project']}", headers=auth(token)).status_code == 404


def test_spider_and_schedule_team_id_follow_project(client, team_a_world, db_session, seed, user_token):
    from app.models import Schedule, Spider
    assert db_session.get(Spider, team_a_world["spider"]).team_id == seed["team_a"]
    resp = client.post(f"{API}/schedules", json={"spider_id": team_a_world["spider"], "cron_expr": "0 * * * *",
                                                 "enabled": False}, headers=auth(user_token))
    assert resp.status_code == 201, resp.text
    assert db_session.get(Schedule, resp.json()["id"]).team_id == seed["team_a"]


def test_shared_credential_reference_requires_platform_permission(client, team_a_world, admin_token, user_token):
    created = client.post(f"{API}/git-credentials", json={"name": "bot", "auth_type": "password",
                                                         "username": "bot", "password": "s3cret"},
                          headers=auth(admin_token))
    assert created.status_code == 201, created.text
    cred_id = created.json()["id"]
    resp = client.put(f"{API}/spiders/{team_a_world['spider']}", json={"git_credential_id": cred_id},
                      headers=auth(user_token))
    assert resp.status_code == 403
    resp = client.put(f"{API}/spiders/{team_a_world['spider']}", json={"git_credential_id": cred_id},
                      headers=auth(admin_token))
    assert resp.status_code == 200


@pytest.mark.parametrize("method,path", [
    ("get", "/users"), ("post", "/nodes"), ("post", "/servers"),
    ("post", "/git-credentials"), ("get", "/tokens"),
    ("get", "/monitoring/health/detail"), ("post", "/teams"),
])
def test_platform_endpoints_need_superuser(client, user_token, method, path):
    """节点 / 服务器 / 共享凭据 / 用户 / token / 团队创建：P5 前仍是平台管理员（platform:*）"""
    resp = _call(client, method, path, {} if method != "get" else None, user_token)
    assert resp.status_code == 403, f"{method} {path} -> {resp.status_code}"


def test_platform_alert_channels_need_platform_permission(client, user_token, seed):
    """V3 P4：团队级规则 / 渠道按 alert:write 可用；平台级（team_id 为空）仅管理员。"""
    from conftest import auth
    resp = client.post(f"{API}/alerts/channels", json={
        "name": "platform", "channel_type": "webhook", "config": {"url": "https://x/y"},
    }, headers=auth(user_token))
    assert resp.status_code == 403
    # 普通用户不能访问其它团队（团队 B）
    resp = client.post(f"{API}/alerts/rules", json={
        "name": "x", "rule_type": "run_failed", "team_id": seed["team_b"], "scope_type": "team",
    }, headers=auth(user_token))
    assert resp.status_code == 404


def test_node_list_needs_team_membership(client, make_member, seed, user_token):
    assert client.get(f"{API}/nodes", headers=auth(user_token)).status_code == 200
    _, nobody = make_member(None, None)
    assert client.get(f"{API}/nodes", headers=auth(nobody)).status_code == 403

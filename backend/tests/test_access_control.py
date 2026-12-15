"""资源归属校验：alice（团队 A 的 maintainer）访问 bob（团队 B）的资源一律 404，平台管理员不受限。

角色矩阵（viewer / developer / maintainer）见 test_permissions.py。"""
import pytest
from starlette.websockets import WebSocketDisconnect

from conftest import API, auth


# ---------------------------- 造数据 ----------------------------

@pytest.fixture
def team_b_world(make_project, make_spider, db_session, seed, upload_dir):
    """团队 B 的项目 / 爬虫 / 任务 / 调度 / 代码目录"""
    from app.models import Schedule, ScheduleType, TaskInstance, TaskStatus, DeployMode

    project = make_project(name="b-project", team_id=seed["team_b"])
    spider = make_spider(project_id=project["id"], name="b-spider")

    code_dir = upload_dir / f"project_{project['id']}" / f"spider_{spider['id']}"
    code_dir.mkdir(parents=True)
    (code_dir / "run.py").write_text("print('b')\n")

    sched = Schedule(
        name="b-sched", project_id=project["id"], spider_id=spider["id"], spider_name="b-spider",
        schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=False,
    )
    db_session.add(sched)
    db_session.flush()
    task = TaskInstance(
        spider_id=spider["id"], spider_name="b-spider", schedule_id=sched.id,
        status=TaskStatus.SUCCESS, deploy_mode=DeployMode.LOCAL,
    )
    db_session.add(task)
    db_session.commit()
    return {"project": project, "spider": spider, "schedule_id": sched.id, "task_id": task.id}


def _id_routes(w):
    p, s, sc, t = w["project"]["id"], w["spider"]["id"], w["schedule_id"], w["task_id"]
    return [
        # 项目
        ("get", f"/projects/{p}", None),
        ("put", f"/projects/{p}", {"name": "hijack"}),
        ("delete", f"/projects/{p}", None),
        # 爬虫
        ("get", f"/spiders/{s}", None),
        ("put", f"/spiders/{s}", {"description": "hijack"}),
        ("delete", f"/spiders/{s}", None),
        ("post", f"/spiders/{s}/run", {}),
        ("post", f"/spiders/{s}/stop", None),
        # 文件
        ("get", f"/spiders/{s}/files/tree", None),
        ("get", f"/spiders/{s}/files/content?path=run.py", None),
        ("post", f"/spiders/{s}/files/content", {"path": "run.py", "content": "x"}),
        ("post", f"/spiders/{s}/files/create?path=new.py", None),
        ("delete", f"/spiders/{s}/files?path=run.py", None),
        # Git
        ("post", f"/spiders/{s}/git/clone", None),
        ("get", f"/spiders/{s}/git/status", None),
        ("get", f"/spiders/{s}/git/branches", None),
        ("post", f"/spiders/{s}/git/commit", {"message": "x"}),
        ("post", f"/spiders/{s}/git/push", None),
        ("post", f"/spiders/{s}/git/pull", None),
        ("post", f"/spiders/{s}/git/checkout", {"branch": "main"}),
        # 任务
        ("post", "/execution/tasks", {"spider_id": str(s)}),
        ("get", f"/execution/tasks/{t}", None),
        ("get", f"/execution/tasks/{t}/status", None),
        ("get", f"/execution/tasks/{t}/logs", None),
        ("post", f"/execution/tasks/{t}/stop", None),
        ("post", f"/execution/tasks/{t}/pause", None),
        ("post", f"/execution/tasks/{t}/resume", None),
        ("post", f"/execution/tasks/{t}/retry", None),
        ("delete", f"/execution/tasks/{t}", None),
        ("get", f"/execution/tasks/schedule/{sc}", None),
        # 调度
        ("get", f"/schedules/{sc}", None),
        ("put", f"/schedules/{sc}", {"description": "hijack"}),
        ("delete", f"/schedules/{sc}", None),
        ("post", f"/schedules/{sc}/enable", None),
        ("post", f"/schedules/{sc}/disable", None),
        ("post", f"/schedules/{sc}/run-now", None),
        ("get", f"/schedules/{sc}/history", None),
        ("post", "/schedules", {"spider_id": s, "cron_expr": "0 * * * *", "enabled": False}),
    ]


def _call(client, method, path, body, token):
    kwargs = {"headers": auth(token)}
    if body is not None:
        kwargs["json"] = body
    return client.request(method.upper(), f"{API}{path}", **kwargs)


def test_cross_team_access_is_404(client, user_token, team_b_world, db_session, upload_dir):
    """alice 对 bob 团队资源的每一个按 ID 接口都得到 404，且资源没有被改动"""
    from app.models import Project, Schedule, Spider, TaskInstance

    failures = []
    for method, path, body in _id_routes(team_b_world):
        resp = _call(client, method, path, body, user_token)
        if resp.status_code != 404:
            failures.append(f"{method.upper()} {path} -> {resp.status_code} {resp.text[:120]}")
    assert not failures, "\n".join(failures)

    w = team_b_world
    db_session.expire_all()
    assert db_session.get(Project, w["project"]["id"]).name == "b-project"
    assert db_session.get(Spider, w["spider"]["id"]).description is None
    assert db_session.get(Schedule, w["schedule_id"]).deleted_at is None
    assert db_session.get(TaskInstance, w["task_id"]) is not None
    code_dir = upload_dir / f"project_{w['project']['id']}" / f"spider_{w['spider']['id']}"
    assert (code_dir / "run.py").read_text() == "print('b')\n"
    assert not (code_dir / "new.py").exists()


def test_cross_team_404_matches_nonexistent(client, user_token, team_b_world):
    """无权访问与不存在的响应一致，不泄露存在性"""
    s = team_b_world["spider"]["id"]
    forbidden = client.get(f"{API}/spiders/{s}", headers=auth(user_token))
    missing = client.get(f"{API}/spiders/999999", headers=auth(user_token))
    assert forbidden.status_code == missing.status_code == 404
    assert forbidden.json() == missing.json()


def test_admin_can_access_other_team(client, admin_token, team_b_world):
    w = team_b_world
    h = auth(admin_token)
    assert client.get(f"{API}/projects/{w['project']['id']}", headers=h).status_code == 200
    assert client.get(f"{API}/spiders/{w['spider']['id']}", headers=h).status_code == 200
    assert client.get(f"{API}/execution/tasks/{w['task_id']}", headers=h).status_code == 200
    assert client.get(f"{API}/schedules/{w['schedule_id']}", headers=h).status_code == 200
    content = client.get(f"{API}/spiders/{w['spider']['id']}/files/content", params={"path": "run.py"}, headers=h)
    assert content.status_code == 200 and content.json()["content"] == "print('b')\n"


def test_owner_team_member_can_access(client, user2_token, team_b_world):
    """bob 是团队 B 成员，可以正常访问自己团队的资源"""
    w = team_b_world
    h = auth(user2_token)
    assert client.get(f"{API}/projects/{w['project']['id']}", headers=h).status_code == 200
    assert client.get(f"{API}/spiders/{w['spider']['id']}", headers=h).status_code == 200
    assert client.get(f"{API}/execution/tasks/{w['task_id']}", headers=h).status_code == 200
    assert client.get(f"{API}/schedules/{w['schedule_id']}", headers=h).status_code == 200
    assert client.get(f"{API}/spiders/{w['spider']['id']}/files/content",
                      params={"path": "run.py"}, headers=h).status_code == 200


def test_lists_are_filtered_by_team(client, user_token, user2_token, admin_token, team_b_world, make_project,
                                    make_spider, seed):
    a_project = make_project(name="a-project", team_id=seed["team_a"])
    make_spider(project_id=a_project["id"], name="a-spider")

    def names(token, path, key="name"):
        body = client.get(f"{API}{path}", headers=auth(token)).json()
        items = body["items"] if isinstance(body, dict) else body
        return sorted(i[key] for i in items)

    assert names(user_token, "/projects") == ["a-project"]
    assert names(user2_token, "/projects") == ["b-project"]
    assert names(admin_token, "/projects") == ["a-project", "b-project"]

    assert names(user_token, "/spiders") == ["a-spider"]
    assert names(user_token, f"/spiders?project_id={team_b_world['project']['id']}") == []
    assert names(user2_token, "/spiders") == ["b-spider"]

    assert names(user_token, "/schedules") == []
    assert names(user2_token, "/schedules") == ["b-sched"]

    for path in ("/execution/tasks", "/execution/tasks/recent", "/execution/tasks/status/success"):
        assert names(user_token, path, key="id") == [], path
        assert names(user2_token, path, key="id") == [team_b_world["task_id"]], path
    stats = client.get(f"{API}/execution/tasks/stats/summary", headers=auth(user_token)).json()
    assert stats["total"] == 0
    stats = client.get(f"{API}/execution/tasks/stats/summary", headers=auth(admin_token)).json()
    assert stats["total"] == 1


def test_task_of_deleted_spider_still_scoped_by_schedule(client, user_token, user2_token, team_b_world, db_session):
    """爬虫删除后任务的 spider_id 为空，仍可经调度归属到团队 B"""
    from app.models import TaskInstance
    db_session.query(TaskInstance).filter(TaskInstance.id == team_b_world["task_id"]).update({"spider_id": None})
    db_session.commit()
    t = team_b_world["task_id"]
    assert client.get(f"{API}/execution/tasks/{t}", headers=auth(user2_token)).status_code == 200
    assert client.get(f"{API}/execution/tasks/{t}", headers=auth(user_token)).status_code == 404


def test_create_project_requires_team_membership(client, user_token, seed):
    h = auth(user_token)
    resp = client.post(f"{API}/projects", json={"name": "x", "team_id": seed["team_b"]}, headers=h)
    assert resp.status_code == 404
    resp = client.post(f"{API}/projects", json={"name": "x", "team_id": seed["team_a"]}, headers=h)
    assert resp.status_code == 201


def test_create_spider_in_other_team_project_is_404(client, user_token, team_b_world):
    resp = client.post(f"{API}/spiders", json={"name": "evil", "project_id": team_b_world["project"]["id"]},
                       headers=auth(user_token))
    assert resp.status_code == 404


def test_stop_with_task_of_other_spider_is_404(client, user2_token, team_b_world, make_spider, seed):
    """stop 接口的 task_id 必须属于该爬虫"""
    other = make_spider(project_id=team_b_world["project"]["id"], name="b-other")
    resp = client.post(f"{API}/spiders/{other['id']}/stop", params={"task_id": team_b_world["task_id"]},
                       headers=auth(user2_token))
    assert resp.status_code == 404


def test_user_without_team_sees_nothing(client, login, db_session, seed, make_project):
    """V3 P1 删除了 P0 的过渡规则：不属于任何团队的用户不再被视为默认团队成员"""
    from app.models import TeamMember
    db_session.query(TeamMember).filter(TeamMember.user_id == seed["bob"]).delete()
    db_session.commit()
    make_project(name="a-project", team_id=seed["team_a"])
    make_project(name="b-project", team_id=seed["team_b"])

    token = login("bob", "bob-pass-123").json()["access_token"]
    body = client.get(f"{API}/projects", headers=auth(token)).json()
    assert body["items"] == [] and body["total"] == 0
    resp = client.post(f"{API}/projects", json={"name": "x", "team_id": seed["team_a"]}, headers=auth(token))
    assert resp.status_code == 404


# ---------------------------- WebSocket ----------------------------

def _ws_rejected(client, task_id, token):
    url = f"/ws/tasks/{task_id}" + (f"?token={token}" if token is not None else "")
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(url) as ws:
            ws.receive_json()
    return exc.value.code


def test_websocket_rejects_other_team_task(client, user_token, team_b_world):
    assert _ws_rejected(client, team_b_world["task_id"], user_token) == 4401


def test_websocket_rejects_missing_or_bad_token(client, team_b_world):
    assert _ws_rejected(client, team_b_world["task_id"], None) == 4401
    assert _ws_rejected(client, team_b_world["task_id"], "not-a-jwt") == 4401


def test_websocket_rejects_inactive_user(client, user2_token, team_b_world, db_session, seed):
    from app.models import User
    db_session.query(User).filter(User.id == seed["bob"]).update({"status": "disabled", "is_active": False})
    db_session.commit()
    assert _ws_rejected(client, team_b_world["task_id"], user2_token) == 4401


def test_websocket_rejects_unknown_task(client, admin_token):
    assert _ws_rejected(client, 999999, admin_token) == 4401


def test_websocket_owner_receives_status(client, user2_token, team_b_world):
    with client.websocket_connect(f"/ws/tasks/{team_b_world['task_id']}?token={user2_token}") as ws:
        msg = ws.receive_json()
    assert msg["type"] == "status"
    assert msg["data"]["status"] == "success"


# ---------------------------- 审计 ----------------------------

def test_audit_logs_require_audit_read(client, user_token, admin_token, make_member, seed):
    """audit:read 从 maintainer 起；viewer / developer 403"""
    from app.core.permissions import TeamRole
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER)
    _, dev = make_member(seed["team_a"], TeamRole.DEVELOPER)
    assert client.get(f"{API}/audit/logs", headers=auth(viewer)).status_code == 403
    assert client.get(f"{API}/audit/logs", headers=auth(dev)).status_code == 403
    assert client.get(f"{API}/audit/logs", headers=auth(user_token)).status_code == 200
    assert client.get(f"{API}/audit/logs", headers=auth(admin_token)).status_code == 200

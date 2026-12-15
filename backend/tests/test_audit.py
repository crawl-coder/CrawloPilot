"""V3 P1 操作审计：写接口必须声明审计动作；显式记录与业务同事务；拒绝记 denied；敏感字段脱敏；查询筛选与团队范围。"""
from fastapi.routing import APIRoute

from app.core.audit import mask_changes
from app.core.permissions import TeamRole
from conftest import API, auth, fastapi_app, iter_api_routes


def _rows(db_session, **filters):
    from app.models import AuditLog
    db_session.expire_all()
    q = db_session.query(AuditLog)
    for k, v in filters.items():
        q = q.filter(getattr(AuditLog, k) == v)
    return q.order_by(AuditLog.id).all()


# ---------------------------- 声明检查（CI 用） ----------------------------

def test_every_write_route_declares_audit_action():
    """枚举全部非 GET 路由：每个都必须 @audit_action(...) 或 @no_audit(原因)"""
    missing = []
    routes = iter_api_routes(fastapi_app)
    # 防空转：FastAPI 新版本 app.routes 不再含 include_router 的子路由，必须展开后再检查
    assert len(routes) > 100, f"只枚举到 {len(routes)} 个路由，展开逻辑失效？"
    for path, route in routes:
        if not isinstance(route, APIRoute):
            continue
        if not (set(route.methods) - {"GET", "HEAD", "OPTIONS"}):
            continue
        endpoint = route.endpoint
        declared = getattr(endpoint, "__audit__", None)
        if declared:
            assert "." in declared["action"], f"{path}: 动作应为点分枚举值，实际 {declared['action']}"
            continue
        if getattr(endpoint, "__no_audit__", None):
            continue
        missing.append(f"{sorted(route.methods)} {path} ({endpoint.__module__}.{endpoint.__name__})")
    assert not missing, "以下写接口没有声明审计动作（@audit_action 或 @no_audit）：\n" + "\n".join(missing)


def test_mask_changes():
    masked = mask_changes({"name": "x", "git_password": "p", "password": {"from": "a", "to": "b"},
                           "nested": {"ssh_key": "k", "webhook_url": "https://x"}, "token": None})
    assert masked == {"name": "x", "git_password": "***", "password": {"from": "***", "to": "***"},
                      "nested": {"ssh_key": "***", "webhook_url": "***"}, "token": None}


# ---------------------------- 显式记录 ----------------------------

def test_project_create_logged_with_changes(client, user_token, db_session, seed):
    resp = client.post(f"{API}/projects", json={"name": "audited", "team_id": seed["team_a"]},
                       headers=auth(user_token))
    assert resp.status_code == 201
    rows = _rows(db_session, action="project.create")
    assert len(rows) == 1
    row = rows[0]
    assert row.result == "success" and row.user_id == seed["alice"] and row.team_id == seed["team_a"]
    assert row.resource_type == "project" and row.resource_id == str(resp.json()["id"])
    assert row.changes["name"] == {"from": None, "to": "audited"}
    assert row.request_id and resp.headers["x-request-id"] == row.request_id


def test_spider_changes_mask_secrets(client, user_token, make_project, db_session, seed):
    project = make_project(team_id=seed["team_a"])
    # V3 P3：爬虫上的 git_* 字段忽略（代码源在项目上）；敏感键仍按字段名脱敏
    resp = client.post(f"{API}/spiders", json={"name": "s1", "project_id": project["id"],
                                               "git_url": "https://example.com/r.git",
                                               "git_username": "u", "git_password": "hunter2"},
                       headers=auth(user_token))
    assert resp.status_code == 201, resp.text
    row = _rows(db_session, action="spider.create")[-1]
    assert "hunter2" not in str(row.changes)
    assert "git_password" not in row.changes

    resp = client.put(f"{API}/spiders/{resp.json()['id']}", json={"description": "d"}, headers=auth(user_token))
    assert resp.status_code == 200, resp.text
    row = _rows(db_session, action="spider.update")[-1]
    assert row.changes == {"description": {"from": None, "to": "d"}}

    # 项目默认环境变量里的 token 类键在审计 changes 中脱敏
    created = client.post(f"{API}/projects", json={
        "name": "audit-mask", "team_id": seed["team_a"], "default_env": {"API_TOKEN": "hunter2"},
    }, headers=auth(user_token))
    assert created.status_code == 201, created.text
    row = _rows(db_session, action="project.create")[-1]
    assert row.changes["default_env"]["to"]["API_TOKEN"] == "***"
    assert "hunter2" not in str(row.changes)


def test_user_management_logged(client, admin_token, db_session, seed):
    h = auth(admin_token)
    created = client.post(f"{API}/users", json={"username": "carol", "password": "carol-pass-1"}, headers=h)
    client.post(f"{API}/users/{created.json()['id']}/reset-password", json={"new_password": "carol-pass-2"},
                headers=h)
    client.post(f"{API}/users/{created.json()['id']}/toggle-status", headers=h)
    actions = [r.action for r in _rows(db_session) if r.action.startswith("user.")]
    assert actions == ["user.create", "user.password.reset", "user.status.toggle"]
    assert all("carol-pass" not in str(r.changes) for r in _rows(db_session))


def test_failed_business_rule_rolls_back_explicit_log(client, admin_token, db_session, seed):
    """业务失败（事务回滚）时不留下 success 记录，只有兜底的 failed 记录"""
    resp = client.delete(f"{API}/teams/{seed['team_a']}/members/{seed['admin']}", headers=auth(admin_token))
    assert resp.status_code == 400
    rows = _rows(db_session, action="team.member.remove")
    assert [r.result for r in rows] == ["failed"]


# ---------------------------- 兜底与拒绝 ----------------------------

def test_fallback_records_declared_action(client, admin_token, db_session):
    """告警渠道接口没有显式 audit.log：中间件按声明动作补记"""
    resp = client.post(f"{API}/alerts/channels", json={"name": "dd", "channel_type": "dingtalk",
                                                       "webhook_url": "https://oapi.dingtalk.com/x"},
                       headers=auth(admin_token))
    assert resp.status_code == 201
    rows = _rows(db_session, action="alert.channel.create")
    assert len(rows) == 1 and rows[0].result == "success" and rows[0].username == "admin"


def test_forbidden_write_logged_as_denied(client, make_member, make_spider, db_session, seed):
    spider = make_spider(name="s1")
    uid, token = make_member(seed["team_a"], TeamRole.VIEWER)
    resp = client.put(f"{API}/spiders/{spider['id']}", json={"description": "x"}, headers=auth(token))
    assert resp.status_code == 403
    rows = _rows(db_session, action="spider.update")
    assert len(rows) == 1
    row = rows[0]
    assert row.result == "denied" and row.user_id == uid and row.team_id == seed["team_a"]
    assert row.resource_id == str(spider["id"]) and "spider:write" in row.detail


def test_cross_team_probe_logged_as_denied(client, user2_token, make_spider, db_session, seed):
    spider = make_spider(name="s1")   # 团队 A
    assert client.get(f"{API}/spiders/{spider['id']}", headers=auth(user2_token)).status_code == 404
    rows = _rows(db_session, result="denied")
    assert len(rows) == 1 and rows[0].action == "access.denied" and rows[0].user_id == seed["bob"]
    # 真正不存在的资源不记
    client.get(f"{API}/spiders/999999", headers=auth(user2_token))
    assert len(_rows(db_session, result="denied")) == 1


def test_platform_denied_logged(client, user_token, db_session):
    assert client.post(f"{API}/teams", json={"name": "x"}, headers=auth(user_token)).status_code == 403
    rows = _rows(db_session, action="team.create")
    assert [r.result for r in rows] == ["denied"]


def test_api_token_actor_recorded(client, user_token, db_session, seed):
    plain = client.post(f"{API}/auth/me/tokens", json={"name": "ci"}, headers=auth(user_token)).json()
    client.post(f"{API}/projects", json={"name": "via-token", "team_id": seed["team_a"]},
                headers=auth(plain["token"]))
    row = _rows(db_session, action="project.create")[-1]
    assert row.actor_type == "api_token" and row.token_id == plain["id"] and row.user_id == seed["alice"]
    token_row = _rows(db_session, action="token.create")[-1]
    assert token_row.resource_type == "api_token"
    assert plain["token"] not in str(token_row.changes) and plain["token"] not in str(token_row.detail)


def test_register_and_password_change_logged(client, user_token, db_session, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "ALLOW_OPEN_REGISTER", True)
    client.post(f"{API}/auth/register", json={"username": "newbie", "password": "newbie-pass-1"})
    client.put(f"{API}/auth/me/password", json={"old_password": "alice-pass-123", "new_password": "alice-pass-456"},
               headers=auth(user_token))
    reg = _rows(db_session, action="auth.register")
    assert len(reg) == 1 and reg[0].username == "newbie"
    pw = _rows(db_session, action="auth.password.change")
    assert len(pw) == 1 and "alice-pass" not in str(pw[0].changes)


# ---------------------------- 查询 ----------------------------

def test_audit_list_filters_and_team_scope(client, admin_token, user_token, make_project, db_session, seed):
    make_project(name="pa", team_id=seed["team_a"])
    make_project(name="pb", team_id=seed["team_b"])
    client.put(f"{API}/users/{seed['bob']}", json={"full_name": "B"}, headers=auth(admin_token))

    body = client.get(f"{API}/audit/logs", headers=auth(admin_token)).json()
    assert set(body) >= {"total", "items"} and body["total"] == len(body["items"]) >= 3

    by_action = client.get(f"{API}/audit/logs", params={"action": "project.*"}, headers=auth(admin_token)).json()
    assert sorted(i["resource_name"] for i in by_action["items"]) == ["pa", "pb"]
    by_team = client.get(f"{API}/audit/logs", params={"team_id": seed["team_b"]}, headers=auth(admin_token)).json()
    assert [i["resource_name"] for i in by_team["items"]] == ["pb"]
    assert client.get(f"{API}/audit/logs", params={"result": "denied"},
                      headers=auth(admin_token)).json()["total"] == 0

    # alice（团队 A 的 maintainer，有 audit:read）：只看团队 A 的记录
    mine = client.get(f"{API}/audit/logs", headers=auth(user_token)).json()
    assert {i["team_id"] for i in mine["items"]} == {seed["team_a"]}
    assert [i["resource_name"] for i in mine["items"]] == ["pa"]
    assert client.get(f"{API}/audit/logs", params={"team_id": seed["team_b"]},
                      headers=auth(user_token)).status_code == 404

    page = client.get(f"{API}/audit/logs", params={"limit": 1, "skip": 1}, headers=auth(admin_token)).json()
    assert len(page["items"]) == 1 and page["total"] == body["total"]

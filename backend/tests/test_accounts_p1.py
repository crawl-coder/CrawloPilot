"""V3 P1 认证加固、API Token、团队与成员。"""
from datetime import timedelta

import jwt
import pytest

from app.core.permissions import TeamRole
from conftest import ADMIN, API, TEST_JWT_SECRET, USER_A, auth


def _me(client, token):
    return client.get(f"{API}/auth/me", headers=auth(token))


# ============================ token_version 吊销 ============================

def test_jwt_carries_token_version(user_token):
    claims = jwt.decode(user_token, TEST_JWT_SECRET, algorithms=["HS256"])
    assert claims["ver"] == 0


def test_change_password_revokes_old_jwt(client, user_token, login):
    resp = client.put(f"{API}/auth/me/password", json={"old_password": USER_A["password"],
                                                        "new_password": "alice-new-pass-1"},
                      headers=auth(user_token))
    assert resp.status_code == 200, resp.text
    new_token = resp.json()["access_token"]
    old = _me(client, user_token)
    assert old.status_code == 401 and old.json()["code"] == "token_revoked"
    assert _me(client, new_token).status_code == 200
    assert login("alice", USER_A["password"]).status_code == 401
    assert login("alice", "alice-new-pass-1").status_code == 200


def test_change_password_requires_old_password(client, user_token):
    resp = client.put(f"{API}/auth/me/password", json={"old_password": "wrong", "new_password": "whatever-123"},
                      headers=auth(user_token))
    assert resp.status_code == 400
    assert _me(client, user_token).status_code == 200


def test_logout_revokes_token(client, user_token):
    assert client.post(f"{API}/auth/logout", headers=auth(user_token)).status_code == 200
    assert _me(client, user_token).status_code == 401


def test_disable_user_revokes_token(client, admin_token, user_token, seed):
    resp = client.post(f"{API}/users/{seed['alice']}/toggle-status", headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["status"] == "disabled"
    assert _me(client, user_token).status_code == 401
    # 重新启用后旧 token 仍然无效（ver 已变）
    client.post(f"{API}/users/{seed['alice']}/toggle-status", headers=auth(admin_token))
    assert _me(client, user_token).status_code == 401


def test_admin_reset_password_forces_change(client, admin_token, user_token, login, seed):
    resp = client.post(f"{API}/users/{seed['alice']}/reset-password", json={"new_password": "reset-pass-123"},
                       headers=auth(admin_token))
    assert resp.status_code == 200
    assert _me(client, user_token).status_code == 401

    body = login("alice", "reset-pass-123").json()
    assert body["must_change_password"] is True
    token = body["access_token"]
    me = _me(client, token)
    assert me.status_code == 200 and me.json()["must_change_password"] is True
    blocked = client.get(f"{API}/projects", headers=auth(token))
    assert blocked.status_code == 403 and blocked.json()["code"] == "password_change_required"

    changed = client.put(f"{API}/auth/me/password", json={"old_password": "reset-pass-123",
                                                           "new_password": "alice-final-123"}, headers=auth(token))
    assert changed.status_code == 200
    new_token = changed.json()["access_token"]
    assert client.get(f"{API}/projects", headers=auth(new_token)).status_code == 200
    assert _me(client, new_token).json()["must_change_password"] is False


def test_must_change_password_blocks_websocket_and_metrics(client, db_session, seed, admin_token):
    from app.models import User
    db_session.query(User).filter(User.id == seed["admin"]).update({"must_change_password": True})
    db_session.commit()
    assert client.get("/metrics", headers=auth(admin_token)).status_code == 403
    assert client.get(f"{API}/users", headers=auth(admin_token)).json()["code"] == "password_change_required"


# ============================ 登录锁定 ============================

def test_login_lockout_after_five_failures(login, db_session, seed):
    from app.core.time_utils import cn_now
    from app.models import LoginLog, User
    for _ in range(4):
        assert login("alice", "wrong-password").status_code == 401
    assert login("alice", "wrong-password").status_code == 401     # 第 5 次：锁定
    locked = login("alice", USER_A["password"])                    # 正确口令也被拒
    assert locked.status_code == 423 and locked.json()["code"] == "account_locked"
    codes = [r.failure_code for r in db_session.query(LoginLog).order_by(LoginLog.id)]
    assert codes == ["bad_credentials"] * 4 + ["locked", "locked"]

    db_session.query(User).filter(User.id == seed["alice"]).update(
        {"locked_until": cn_now() - timedelta(seconds=1)})
    db_session.commit()
    assert login("alice", USER_A["password"]).status_code == 200
    db_session.expire_all()
    user = db_session.get(User, seed["alice"])
    assert user.failed_login_count == 0 and user.locked_until is None and user.last_login_at is not None


def test_successful_login_resets_failure_count(login, db_session, seed):
    from app.models import User
    login("alice", "wrong-password")
    login("alice", "wrong-password")
    assert login("alice", USER_A["password"]).status_code == 200
    db_session.expire_all()
    assert db_session.get(User, seed["alice"]).failed_login_count == 0


# ============================ 来源 IP ============================

def test_client_ip_respects_trusted_proxies(monkeypatch):
    from app.core import auth as core_auth
    from app.core.config import settings
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "")
    assert core_auth.client_ip_from("10.0.0.5", "1.2.3.4") == "10.0.0.5"          # 不信任：忽略 XFF
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "10.0.0.0/8, 127.0.0.1")
    assert core_auth.client_ip_from("10.0.0.5", "1.2.3.4") == "1.2.3.4"
    assert core_auth.client_ip_from("10.0.0.5", "6.6.6.6, 1.2.3.4, 10.0.0.9") == "1.2.3.4"   # 跳过可信代理
    assert core_auth.client_ip_from("8.8.8.8", "1.2.3.4") == "8.8.8.8"           # 对端不可信


def test_login_log_ignores_spoofed_forwarded_for(client, db_session):
    from app.models import LoginLog
    client.post(f"{API}/auth/login", data={"username": "alice", "password": "x"},
                headers={"X-Forwarded-For": "6.6.6.6"})
    assert db_session.query(LoginLog).one().ip != "6.6.6.6"


# ============================ 注册与审批 ============================

def test_open_register_creates_pending_user_and_approval(client, admin_token, login, monkeypatch, seed):
    from app.core.config import settings
    monkeypatch.setattr(settings, "ALLOW_OPEN_REGISTER", True)
    resp = client.post(f"{API}/auth/register", json={"username": "newbie", "password": "newbie-pass-1"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "pending" and resp.json()["teams"] == []
    uid = resp.json()["id"]

    pending = login("newbie", "newbie-pass-1")
    assert pending.status_code == 403 and pending.json()["code"] == "account_pending"

    listed = client.get(f"{API}/users", params={"status": "pending"}, headers=auth(admin_token)).json()
    assert [u["username"] for u in listed["items"]] == ["newbie"]

    approved = client.post(f"{API}/users/{uid}/approve", json={"team_id": seed["team_a"]},
                           headers=auth(admin_token))
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "active"
    assert approved.json()["teams"] == [{"id": seed["team_a"], "name": "团队A", "role": "viewer"}]
    token = login("newbie", "newbie-pass-1").json()["access_token"]
    assert _me(client, token).json()["teams"][0]["role"] == "viewer"
    assert client.post(f"{API}/users/{uid}/approve", headers=auth(admin_token)).status_code == 400


def test_register_by_admin_is_active(client, admin_token):
    resp = client.post(f"{API}/auth/register", json={"username": "made", "password": "made-pass-123"},
                       headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["status"] == "active"


def test_register_closed_for_anonymous(client):
    assert client.post(f"{API}/auth/register", json={"username": "x", "password": "x-pass-1234"}).status_code == 403


# ============================ 本人资料 ============================

def test_patch_me(client, user_token):
    resp = client.patch(f"{API}/auth/me", json={"full_name": "Alice Liddell"}, headers=auth(user_token))
    assert resp.status_code == 200 and resp.json()["full_name"] == "Alice Liddell"
    resp = client.patch(f"{API}/auth/me", json={"email": "bob@example.com"}, headers=auth(user_token))
    assert resp.status_code == 400


# ============================ API Token ============================

def _create_token(client, token, **body):
    body.setdefault("name", "t")
    resp = client.post(f"{API}/auth/me/tokens", json=body, headers=auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_api_token_lifecycle(client, user_token, make_project, seed, db_session):
    from app.models import ApiToken
    make_project(name="a-project", team_id=seed["team_a"])
    created = _create_token(client, user_token, name="ci", scopes=["project:read"])
    plain = created["token"]
    assert plain.startswith(f"cpt_{created['prefix']}_")
    row = db_session.get(ApiToken, created["id"])
    assert row.token_hash != plain and plain not in str(row.token_hash)

    listed = client.get(f"{API}/auth/me/tokens", headers=auth(user_token)).json()
    assert [t["name"] for t in listed] == ["ci"] and "token" not in listed[0]

    h = auth(plain)
    assert [p["name"] for p in client.get(f"{API}/projects", headers=h).json()["items"]] == ["a-project"]
    # 用户有 project:write，但不在作用域里
    assert client.post(f"{API}/projects", json={"name": "x", "team_id": seed["team_a"]}, headers=h).status_code == 403
    # token 不能再创建 token / 改密码
    assert client.post(f"{API}/auth/me/tokens", json={"name": "x"}, headers=h).status_code == 403
    me = _me(client, plain).json()
    assert me["auth"]["actor_type"] == "api_token"
    assert me["teams"][0]["permissions"] == ["project:read"]

    db_session.expire_all()
    assert db_session.get(ApiToken, created["id"]).last_used_at is not None

    assert client.delete(f"{API}/auth/me/tokens/{created['id']}", headers=auth(user_token)).status_code == 200
    assert client.get(f"{API}/projects", headers=h).status_code == 401


def test_api_token_invalid_inputs(client, user_token, seed):
    assert client.post(f"{API}/auth/me/tokens", json={"name": "x", "scopes": ["root"]},
                       headers=auth(user_token)).status_code == 400
    assert client.post(f"{API}/auth/me/tokens", json={"name": "x", "team_id": seed["team_b"]},
                       headers=auth(user_token)).status_code == 404
    assert client.get(f"{API}/auth/me", headers=auth("cpt_nope_nope")).status_code == 401
    assert client.get(f"{API}/auth/me", headers=auth("cpt_broken")).status_code == 401


def test_api_token_survives_password_change_but_not_disable(client, user_token, admin_token, seed):
    plain = _create_token(client, user_token)["token"]
    client.put(f"{API}/auth/me/password", json={"old_password": USER_A["password"],
                                                "new_password": "alice-new-pass-1"}, headers=auth(user_token))
    assert _me(client, plain).status_code == 200
    client.post(f"{API}/users/{seed['alice']}/toggle-status", headers=auth(admin_token))
    assert _me(client, plain).status_code == 401


def test_team_bound_token_invalid_after_removal(client, user_token, admin_token, seed, make_project):
    make_project(name="a-project", team_id=seed["team_a"])
    plain = _create_token(client, user_token, team_id=seed["team_a"])["token"]
    assert client.get(f"{API}/projects", headers=auth(plain)).json()["total"] == 1
    resp = client.delete(f"{API}/teams/{seed['team_a']}/members/{seed['alice']}", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    resp = client.get(f"{API}/projects", headers=auth(plain))
    assert resp.status_code == 401 and resp.json()["code"] == "token_team_revoked"


def test_unbound_token_loses_team_when_member_removed(client, user_token, admin_token, seed, make_project):
    make_project(name="a-project", team_id=seed["team_a"])
    plain = _create_token(client, user_token)["token"]
    client.delete(f"{API}/teams/{seed['team_a']}/members/{seed['alice']}", headers=auth(admin_token))
    assert client.get(f"{API}/projects", headers=auth(plain)).json()["total"] == 0


def test_expired_token_rejected(client, user_token, db_session):
    from app.core.time_utils import cn_now
    from app.models import ApiToken
    created = _create_token(client, user_token, expires_in_days=1)
    db_session.query(ApiToken).filter(ApiToken.id == created["id"]).update(
        {"expires_at": cn_now() - timedelta(minutes=1)})
    db_session.commit()
    resp = _me(client, created["token"])
    assert resp.status_code == 401 and resp.json()["code"] == "token_expired"


def test_metrics_with_api_token(client, admin_token, user_token):
    metrics_token = _create_token(client, admin_token, name="prom", scopes=["metrics:read"])["token"]
    assert client.get("/metrics", headers=auth(metrics_token)).status_code == 200
    # metrics:read 是平台权限：普通成员的 JWT 与 token 都不行
    assert client.get("/metrics", headers=auth(user_token)).status_code == 403
    other = _create_token(client, admin_token, name="ro", scopes=["project:read"])["token"]
    assert client.get("/metrics", headers=auth(other)).status_code == 403
    assert client.get("/metrics", headers=auth("cpt_bad_bad")).status_code == 401
    # metrics token 不能用来管理用户
    assert client.get(f"{API}/users", headers=auth(metrics_token)).status_code == 403


def test_websocket_accepts_api_token(client, user_token, make_spider, db_session, seed):
    from app.models import TaskInstance, TaskStatus, DeployMode
    spider = make_spider(name="ws-spider")
    task = TaskInstance(spider_id=spider["id"], spider_name="ws-spider", status=TaskStatus.SUCCESS,
                        deploy_mode=DeployMode.LOCAL)
    db_session.add(task)
    db_session.commit()
    plain = _create_token(client, user_token, scopes=["task:read"])["token"]
    with client.stream("GET", f"{API}/runs/{task.id}/events", headers=auth(plain)) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    assert "event: status" in body and "event: end" in body
    # 旧的 WebSocket 端点已删除
    assert client.get("/ws/tasks/1").status_code == 404


def test_admin_token_management(client, admin_token, user_token, seed):
    created = _create_token(client, user_token, name="alice-ci")
    listed = client.get(f"{API}/tokens", headers=auth(admin_token)).json()
    assert [(t["username"], t["name"]) for t in listed] == [("alice", "alice-ci")]
    assert client.delete(f"{API}/tokens/{created['id']}", headers=auth(admin_token)).status_code == 200
    assert _me(client, created["token"]).status_code == 401
    assert client.get(f"{API}/tokens", headers=auth(admin_token)).json() == []


# ============================ 团队与成员 ============================

def test_list_teams_only_mine(client, user_token, admin_token):
    mine = client.get(f"{API}/teams", headers=auth(user_token)).json()
    assert [(t["name"], t["my_role"]) for t in mine] == [("团队A", "maintainer")]
    assert {t["name"] for t in client.get(f"{API}/teams", headers=auth(admin_token)).json()} == {"团队A", "团队B"}


def test_create_and_update_team(client, admin_token, user_token, seed):
    assert client.post(f"{API}/teams", json={"name": "X"}, headers=auth(user_token)).status_code == 403
    resp = client.post(f"{API}/teams", json={"name": "Data Team", "owner_id": seed["alice"]},
                       headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    team = resp.json()
    assert team["slug"] == "data-team"
    members = client.get(f"{API}/teams/{team['id']}/members", headers=auth(user_token)).json()
    assert [(m["username"], m["role"]) for m in members] == [("alice", "owner")]
    # alice 是 owner：可以改团队
    resp = client.patch(f"{API}/teams/{team['id']}", json={"description": "d"}, headers=auth(user_token))
    assert resp.status_code == 200
    # alice 在团队 A 是 maintainer：不能改团队本身
    assert client.patch(f"{API}/teams/{seed['team_a']}", json={"description": "d"},
                        headers=auth(user_token)).status_code == 403
    # 团队 B：看不见
    assert client.patch(f"{API}/teams/{seed['team_b']}", json={"description": "d"},
                        headers=auth(user_token)).status_code == 404


def test_member_management_constraints(client, admin_token, user_token, make_member, seed):
    team = seed["team_a"]
    viewer_id, viewer_token = make_member(None, None, username="carol")
    h = auth(user_token)    # alice：maintainer
    # maintainer 可以加成员、改成员角色
    resp = client.post(f"{API}/teams/{team}/members", json={"user_id": viewer_id, "role": "viewer"}, headers=h)
    assert resp.status_code == 201, resp.text
    assert client.post(f"{API}/teams/{team}/members", json={"user_id": viewer_id, "role": "viewer"},
                       headers=h).status_code == 409
    assert client.patch(f"{API}/teams/{team}/members/{viewer_id}", json={"role": "developer"},
                        headers=h).status_code == 200
    # maintainer 不能任免 owner
    assert client.patch(f"{API}/teams/{team}/members/{viewer_id}", json={"role": "owner"},
                        headers=h).status_code == 403
    assert client.patch(f"{API}/teams/{team}/members/{seed['admin']}", json={"role": "viewer"},
                        headers=h).status_code == 403
    assert client.delete(f"{API}/teams/{team}/members/{seed['admin']}", headers=h).status_code == 403
    # viewer 不能管理成员
    resp = client.post(f"{API}/teams/{team}/members", json={"user_id": seed["bob"], "role": "viewer"},
                       headers=auth(viewer_token))
    assert resp.status_code == 403
    # 必须保留至少一个 owner
    ha = auth(admin_token)
    resp = client.patch(f"{API}/teams/{team}/members/{seed['admin']}", json={"role": "maintainer"}, headers=ha)
    assert resp.status_code == 400
    assert client.delete(f"{API}/teams/{team}/members/{seed['admin']}", headers=ha).status_code == 400
    # 先提一个新 owner，再降级原 owner
    assert client.patch(f"{API}/teams/{team}/members/{seed['alice']}", json={"role": "owner"},
                        headers=ha).status_code == 200
    assert client.patch(f"{API}/teams/{team}/members/{seed['admin']}", json={"role": "maintainer"},
                        headers=ha).status_code == 200
    # maintainer 可以移出普通成员
    assert client.delete(f"{API}/teams/{team}/members/{viewer_id}", headers=h).status_code == 200


def test_archive_team(client, admin_token, make_project, seed):
    ha = auth(admin_token)
    make_project(name="p", team_id=seed["team_b"])
    assert client.delete(f"{API}/teams/{seed['team_b']}", headers=ha).status_code == 409
    team = client.post(f"{API}/teams", json={"name": "Empty"}, headers=ha).json()
    assert client.delete(f"{API}/teams/{team['id']}", headers=ha).status_code == 200
    assert "Empty" not in {t["name"] for t in client.get(f"{API}/teams", headers=ha).json()}
    # 归档后不能在其下建项目
    assert client.post(f"{API}/projects", json={"name": "x", "team_id": team["id"]}, headers=ha).status_code == 404


def test_admin_user_edit_manages_memberships(client, admin_token, seed):
    resp = client.put(f"{API}/users/{seed['bob']}", json={"teams": [
        {"team_id": seed["team_a"], "role": "developer"}, {"team_id": seed["team_b"], "role": "maintainer"},
    ]}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert sorted((t["name"], t["role"]) for t in resp.json()["teams"]) == [
        ("团队A", "developer"), ("团队B", "maintainer")]
    users = client.get(f"{API}/users", params={"team_id": seed["team_a"]}, headers=auth(admin_token)).json()
    assert "bob" in {u["username"] for u in users["items"]}


def test_permissions_catalog(client, user_token):
    body = client.get(f"{API}/teams/roles", headers=auth(user_token)).json()
    assert set(body["roles"]) == {r.value for r in TeamRole}
    assert any(p["code"] == "metrics:read" and p["platform"] for p in body["permissions"])


@pytest.mark.parametrize("path", ["/auth/me/password"])
def test_password_change_with_api_token_rejected(client, user_token, path):
    plain = _create_token(client, user_token)["token"]
    resp = client.put(f"{API}{path}", json={"old_password": USER_A["password"], "new_password": "zzzzzzzz1"},
                      headers=auth(plain))
    assert resp.status_code == 403


def test_init_db_admin_is_superuser_owner(db_session, seed, monkeypatch):
    import init_db
    from app.models import Team, TeamMember, User
    db_session.query(User).filter(User.id == seed["admin"]).update({"username": "old-admin"})
    db_session.commit()
    monkeypatch.delenv("INITIAL_ADMIN_PASSWORD", raising=False)
    user = init_db.init_admin_user(db_session)
    assert user.is_superuser and user.must_change_password
    team = init_db.init_default_team(db_session)
    init_db.ensure_owner(db_session, team, user)
    init_db.ensure_owner(db_session, team, user)
    rows = db_session.query(TeamMember).filter(TeamMember.team_id == team.id).all()
    assert [(r.user_id, r.role.value) for r in rows] == [(user.id, "owner")]
    assert db_session.get(Team, team.id).slug


def test_admin_login_reports_must_change(login, db_session, seed):
    from app.models import User
    db_session.query(User).filter(User.id == seed["admin"]).update({"must_change_password": True})
    db_session.commit()
    assert login(ADMIN["username"], ADMIN["password"]).json()["must_change_password"] is True

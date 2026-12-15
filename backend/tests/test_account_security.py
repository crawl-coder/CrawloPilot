"""账号与治理：响应脱敏、重置密码、密码策略、管理员自保护、/auth/config、/health、密钥校验、初始管理员口令。"""
import logging

import pytest

from conftest import ADMIN, API, USER_A, auth


# ---------------------------- 响应脱敏 ----------------------------

def test_user_responses_have_no_password_hash_or_git_credentials(client, admin_token, user_token, db_session, seed):
    from app.models import User
    db_session.query(User).filter(User.id == seed["alice"]).update({"git_credentials": "gAAAA-encrypted-blob"})
    db_session.commit()
    h = auth(admin_token)
    bodies = [
        *client.get(f"{API}/users", headers=h).json()["items"],
        client.get(f"{API}/users/{seed['alice']}", headers=h).json(),
        client.put(f"{API}/users/{seed['alice']}", json={"full_name": "A"}, headers=h).json(),
        client.post(f"{API}/users", json={"username": "carol", "password": "carol-pass-1"}, headers=h).json(),
        client.get(f"{API}/auth/me", headers=auth(user_token)).json(),
    ]
    for body in bodies:
        assert "password_hash" not in body, body
        assert "git_credentials" not in body, body
        assert "$2b$" not in str(body) and "gAAAA" not in str(body)


def test_alert_channel_webhook_masked_for_non_admin(client, admin_token, user_token):
    """V3 P4：渠道配置一律脱敏（明文与密文都不回显）；平台级渠道仅管理员可见 / 可管理。"""
    url = "https://oapi.dingtalk.com/robot/send?access_token=very-secret-token"
    created = client.post(f"{API}/alerts/channels", json={"name": "dd", "channel_type": "dingtalk",
                                                          "webhook_url": url}, headers=auth(admin_token))
    assert created.status_code == 201, created.text
    assert created.json()["config"]["webhook_url"] == "https://oapi.dingtalk.com/***"
    assert "very-secret-token" not in str(created.json())

    # 平台级渠道不出现在普通用户列表里（跨团队 / 平台隔离）
    as_user = client.get(f"{API}/alerts/channels", headers=auth(user_token)).json()
    assert as_user == []

    # 管理员同样只看到脱敏值，不回显明文 URL
    as_admin = client.get(f"{API}/alerts/channels", headers=auth(admin_token)).json()
    assert as_admin[0]["webhook_url"] == "https://oapi.dingtalk.com/***"
    assert as_admin[0]["config"]["webhook_url"] == "https://oapi.dingtalk.com/***"
    assert "very-secret-token" not in str(as_admin)
    assert "gAAAA" not in str(as_admin)


# ---------------------------- 重置密码 / 密码策略 ----------------------------

def test_reset_password_via_body(client, admin_token, login, seed):
    resp = client.post(f"{API}/users/{seed['alice']}/reset-password", json={"new_password": "brand-new-pass"},
                       headers=auth(admin_token))
    assert resp.status_code == 200
    assert login("alice", "brand-new-pass").status_code == 200
    assert login("alice", USER_A["password"]).status_code == 401


def test_reset_password_query_still_works_but_deprecated(client, admin_token, login, seed, caplog):
    with caplog.at_level(logging.WARNING, logger="app.api.v1.users"):
        resp = client.post(f"{API}/users/{seed['alice']}/reset-password",
                           params={"new_password": "query-pass-123"}, headers=auth(admin_token))
    assert resp.status_code == 200
    assert login("alice", "query-pass-123").status_code == 200
    assert any("已弃用" in r.getMessage() for r in caplog.records)
    assert not any("query-pass-123" in r.getMessage() for r in caplog.records)


def test_reset_password_missing(client, admin_token, seed):
    resp = client.post(f"{API}/users/{seed['alice']}/reset-password", headers=auth(admin_token))
    assert resp.status_code == 422


@pytest.mark.parametrize("password,fragment", [
    ("short", "至少 8 位"),
    ("a" * 73, "72 字节"),
    ("密" * 25, "72 字节"),          # 25 个汉字 = 75 字节
])
def test_password_policy(client, admin_token, seed, password, fragment):
    h = auth(admin_token)
    resp = client.post(f"{API}/users/{seed['alice']}/reset-password", json={"new_password": password}, headers=h)
    assert resp.status_code == 400 and fragment in resp.json()["detail"]
    resp = client.post(f"{API}/users", json={"username": "dave", "password": password}, headers=h)
    assert resp.status_code == 400 and fragment in resp.json()["detail"]
    resp = client.post(f"{API}/auth/register", json={"username": "erin", "password": password}, headers=h)
    assert resp.status_code == 400 and fragment in resp.json()["detail"]


def test_login_with_overlong_password_is_401_not_500(login):
    assert login(ADMIN["username"], "x" * 200).status_code == 401


# ---------------------------- 管理员自保护 ----------------------------

def test_admin_cannot_deactivate_self(client, admin_token, seed):
    resp = client.put(f"{API}/users/{seed['admin']}", json={"is_active": False}, headers=auth(admin_token))
    assert resp.status_code == 400
    assert client.post(f"{API}/users/{seed['admin']}/toggle-status", headers=auth(admin_token)).status_code == 400
    assert client.delete(f"{API}/users/{seed['admin']}", headers=auth(admin_token)).status_code == 400


def test_admin_cannot_remove_own_admin_role(client, admin_token, db_session, seed):
    resp = client.put(f"{API}/users/{seed['admin']}", json={"is_superuser": False}, headers=auth(admin_token))
    assert resp.status_code == 400
    me = client.get(f"{API}/auth/me", headers=auth(admin_token)).json()
    assert me["is_superuser"] is True


def test_admin_can_manage_other_admins_while_one_remains(client, admin_token, db_session, seed):
    h = auth(admin_token)
    assert client.put(f"{API}/users/{seed['alice']}", json={"is_superuser": True}, headers=h).status_code == 200
    assert client.put(f"{API}/users/{seed['alice']}", json={"is_active": False}, headers=h).status_code == 200
    assert client.put(f"{API}/users/{seed['alice']}", json={"status": "active", "is_superuser": False},
                      headers=h).status_code == 200


def test_last_active_admin_guard(db_session, seed):
    from fastapi import HTTPException
    from app.api.v1.users import _ensure_admin_remains
    from app.models import User
    admin = db_session.get(User, seed["admin"])
    with pytest.raises(HTTPException):
        _ensure_admin_remains(db_session, admin, will_be_active=False, will_be_admin=True)
    with pytest.raises(HTTPException):
        _ensure_admin_remains(db_session, admin, will_be_active=True, will_be_admin=False)
    _ensure_admin_remains(db_session, admin, will_be_active=True, will_be_admin=True)


# ---------------------------- 登录 ----------------------------

def test_login_unknown_username_logged_truncated(login, db_session):
    from app.models import LoginLog
    login("my-password-typed-here", "whatever")
    row = db_session.query(LoginLog).one()
    assert row.success is False
    assert row.username == "my***"
    assert "password" not in row.username


def test_login_wrong_password_for_known_user_keeps_username(login, db_session):
    from app.models import LoginLog
    login("alice", "wrong-password")
    assert db_session.query(LoginLog).one().username == "alice"


def test_inactive_user_login_is_403(login, db_session, seed):
    from app.models import User
    db_session.query(User).filter(User.id == seed["bob"]).update({"status": "disabled", "is_active": False})
    db_session.commit()
    resp = login("bob", "bob-pass-123")
    assert resp.status_code == 403 and resp.json()["code"] == "account_disabled"


def test_auth_config_is_public(client):
    resp = client.get(f"{API}/auth/config")
    assert resp.status_code == 200
    assert resp.json() == {"allow_register": False}


# ---------------------------- /health ----------------------------

def test_public_health_has_no_details(client, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", None)   # 制造一条密钥告警
    body = client.get("/health").json()
    assert "warnings" not in body
    assert body["services"]["database"] == "connected"


def test_public_health_hides_database_error_text(client, monkeypatch):
    import app.core.database as database

    class Boom:
        def execute(self, *a, **k):
            raise RuntimeError("mysql://root:root123@db:3306 refused")

        def close(self):
            pass

    monkeypatch.setattr(database, "SessionLocal", lambda: Boom())
    body = client.get("/health").json()
    assert body["status"] == "degraded"
    assert body["services"]["database"] == "error"
    assert "root123" not in str(body)


def test_health_detail_requires_admin(client, admin_token, user_token):
    assert client.get(f"{API}/monitoring/health/detail", headers=auth(user_token)).status_code == 403
    body = client.get(f"{API}/monitoring/health/detail", headers=auth(admin_token)).json()
    assert body["services"]["database"]["status"] == "connected"
    assert body["warnings"] == []


# ---------------------------- 密钥校验 ----------------------------

GOOD_JWT = "j" * 40
GOOD_CRED = "c" * 40


def _settings(**kw):
    from app.core.config import Settings
    base = {"JWT_SECRET_KEY": GOOD_JWT, "CREDENTIAL_ENCRYPTION_KEY": GOOD_CRED, "DEBUG": False}
    base.update(kw)
    return Settings(_env_file=None, **base)


def test_good_secrets_pass():
    _settings().validate_secrets()


@pytest.mark.parametrize("override", [
    {"JWT_SECRET_KEY": "change-me-jwt-secret-key"},
    {"CREDENTIAL_ENCRYPTION_KEY": "change-me-credential-key"},
    {"JWT_SECRET_KEY": None, "CREDENTIAL_ENCRYPTION_KEY": None},       # 回退源码默认 SECRET_KEY
    {"JWT_SECRET_KEY": "short-key"},
    {"CREDENTIAL_ENCRYPTION_KEY": "x" * 31},
    {"CREDENTIAL_ENCRYPTION_KEY": GOOD_JWT},                           # 两者相同
])
@pytest.mark.parametrize("debug", [False, True])
def test_weak_secrets_rejected_even_in_debug(override, debug):
    with pytest.raises(RuntimeError):
        _settings(DEBUG=debug, **override).validate_secrets()


# ---------------------------- 初始管理员口令 ----------------------------

def _rename_seed_admin(db_session, seed):
    from app.models import User
    db_session.query(User).filter(User.id == seed["admin"]).update({"username": "old-admin"})
    db_session.commit()


def test_init_db_uses_env_password(db_session, seed, monkeypatch, capsys):
    import init_db
    from app.core.security import verify_password
    _rename_seed_admin(db_session, seed)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "env-admin-pass-1")
    user = init_db.init_admin_user(db_session)
    assert verify_password("env-admin-pass-1", user.password_hash)
    assert not verify_password("admin123", user.password_hash)
    assert "env-admin-pass-1" not in capsys.readouterr().out


def test_init_db_generates_random_password_once(db_session, seed, monkeypatch, capsys):
    import init_db
    from app.core.security import verify_password
    _rename_seed_admin(db_session, seed)
    monkeypatch.delenv("INITIAL_ADMIN_PASSWORD", raising=False)
    user = init_db.init_admin_user(db_session)
    out = capsys.readouterr().out
    assert not verify_password("admin123", user.password_hash)
    printed = [w for w in out.split() if len(w) >= 20 and verify_password(w, user.password_hash)]
    assert len(printed) == 1                                   # 随机口令打印且只打印一次
    assert init_db.init_admin_user(db_session).id == user.id   # 再次运行不重建、不再打印
    assert printed[0] not in capsys.readouterr().out


def test_init_db_rejects_weak_env_password(db_session, seed, monkeypatch):
    import init_db
    _rename_seed_admin(db_session, seed)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "short")
    with pytest.raises(ValueError):
        init_db.init_admin_user(db_session)

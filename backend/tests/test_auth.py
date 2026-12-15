"""认证冒烟：登录、/auth/me、未登录 401、JWT 过期时间。"""
import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.core.security import create_access_token, decode_access_token
from conftest import ADMIN, API, TEST_JWT_SECRET, TEST_TOKEN_EXPIRE_MINUTES, USER_A, auth


def test_login_success(login):
    resp = login(ADMIN["username"], ADMIN["password"])
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"].count(".") == 2


def test_login_wrong_password(login):
    resp = login(ADMIN["username"], "wrong-password")
    assert resp.status_code == 401
    assert "access_token" not in resp.json()


def test_login_unknown_user(login):
    assert login("nobody", "whatever").status_code == 401


def test_login_inactive_user(login, db_session, seed):
    from app.models import User
    db_session.query(User).filter(User.id == seed["alice"]).update({"status": "disabled", "is_active": False})
    db_session.commit()
    assert login(USER_A["username"], USER_A["password"]).status_code == 403   # 停用用户返回 403


def test_login_writes_login_log(login, db_session):
    from app.models import LoginLog
    login(ADMIN["username"], ADMIN["password"])
    login(ADMIN["username"], "wrong-password")
    rows = db_session.query(LoginLog).order_by(LoginLog.id).all()
    assert [r.success for r in rows] == [True, False]


def test_me_returns_current_user(client, admin_token, user_token):
    me = client.get(f"{API}/auth/me", headers=auth(admin_token))
    assert me.status_code == 200
    assert me.json()["username"] == "admin"
    assert me.json()["is_superuser"] is True
    assert me.json()["must_change_password"] is False
    assert "password_hash" not in me.json()

    me = client.get(f"{API}/auth/me", headers=auth(user_token)).json()
    assert me["username"] == "alice"
    assert me["is_superuser"] is False
    assert [(t["name"], t["role"]) for t in me["teams"]] == [("团队A", "maintainer")]
    assert "project:write" in me["teams"][0]["permissions"]
    assert "team:write" not in me["teams"][0]["permissions"]


@pytest.mark.parametrize("method,path", [
    ("get", "/auth/me"),
    ("get", "/projects"),
    ("post", "/projects"),
    ("get", "/spiders"),
    ("get", "/execution/tasks"),
    ("get", "/schedules"),
    ("get", "/nodes"),
    ("get", "/users"),
])
def test_unauthenticated_returns_401(client, method, path):
    resp = getattr(client, method)(f"{API}{path}")
    assert resp.status_code == 401, f"{method.upper()} {path} -> {resp.status_code}"


def test_metrics_requires_token(client, admin_token):
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers=auth(admin_token)).status_code == 200


@pytest.mark.parametrize("bad_token", ["", "not-a-jwt", "a.b.c"])
def test_malformed_token_returns_401(client, bad_token):
    assert client.get(f"{API}/auth/me", headers=auth(bad_token)).status_code == 401


def test_token_signed_with_other_key_is_rejected(client, seed):
    forged = jwt.encode(
        {"sub": str(seed["admin"]), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        "another-secret-" + "x" * 32,
        algorithm="HS256",
    )
    assert client.get(f"{API}/auth/me", headers=auth(forged)).status_code == 401


def test_alg_none_token_is_rejected(client, seed):
    forged = jwt.encode({"sub": str(seed["admin"])}, None, algorithm="none")
    assert client.get(f"{API}/auth/me", headers=auth(forged)).status_code == 401


def test_expired_token_returns_401(client, seed):
    expired = create_access_token({"sub": str(seed["admin"])}, expires_delta=timedelta(seconds=-1))
    assert decode_access_token(expired) is None
    assert client.get(f"{API}/auth/me", headers=auth(expired)).status_code == 401


def test_login_token_expiry_matches_config(admin_token, seed):
    """有效期约等于 ACCESS_TOKEN_EXPIRE_MINUTES。

    修正前 exp 用北京时间的 naive 值，会比配置多出 8 小时。"""
    now = time.time()
    claims = jwt.decode(admin_token, TEST_JWT_SECRET, algorithms=["HS256"])
    expected = TEST_TOKEN_EXPIRE_MINUTES * 60

    assert claims["sub"] == str(seed["admin"])
    assert claims["exp"] - claims["iat"] == expected
    assert abs(claims["iat"] - now) < 30
    assert abs(claims["exp"] - (now + expected)) < 30


def test_default_expiry_uses_settings():
    token = create_access_token({"sub": "1"})
    claims = decode_access_token(token)
    assert claims["exp"] - claims["iat"] == TEST_TOKEN_EXPIRE_MINUTES * 60

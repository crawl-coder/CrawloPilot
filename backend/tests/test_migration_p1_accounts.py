"""迁移 p1_accounts 的数据回填：在 SQLite 上按 v3_baseline 建库造数据，再 upgrade 到 p1_accounts 断言。

使用独立的临时库，不使用 conftest 的测试 engine。"""
import importlib.util
import sys
from pathlib import Path

import bcrypt
import pytest
import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p1", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)


def _upgrade(engine, rev):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _hash(pw):
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=4)).decode()


@pytest.fixture
def baseline_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p1.sqlite'}")
    _upgrade(engine, "v3_baseline")
    weak, strong = _hash("admin123"), _hash("something-strong")
    now = "2026-01-01 00:00:00"
    rows = {
        "team": [
            (1, "默认团队", "2026-01-01 00:00:00"),
            (2, "Data Team", "2026-02-01 00:00:00"),
            (3, "data team", "2026-03-01 00:00:00"),   # slug 冲突
        ],
        # id, username, hash, is_active
        "user": [
            (1, "admin", weak, 1),          # admin 角色、弱口令
            (2, "ops", strong, 1),          # admin 角色
            (3, "dev", strong, 1),          # user 角色，已是团队 2 成员（旧值 member）
            (4, "self", strong, 1),         # 无角色（自助注册）
            (5, "gone", strong, 0),         # 停用
            (6, "dup", strong, 1),          # user 角色，team_member 重复行
        ],
    }
    with engine.begin() as conn:
        for tid, name, created in rows["team"]:
            conn.execute(sa.text("INSERT INTO team (id, name, created_at) VALUES (:i, :n, :c)"),
                         {"i": tid, "n": name, "c": created})
        for uid, name, pw, active in rows["user"]:
            conn.execute(sa.text('INSERT INTO "user" (id, username, password_hash, is_active, created_at) '
                                 "VALUES (:i, :n, :p, :a, :c)"), {"i": uid, "n": name, "p": pw, "a": active, "c": now})
        conn.execute(sa.text("INSERT INTO role (id, name) VALUES (1, 'admin'), (2, 'user')"))
        conn.execute(sa.text("INSERT INTO user_role (user_id, role_id) VALUES (1, 1), (2, 1), (3, 2), (5, 2), (6, 2)"))
        conn.execute(sa.text(
            "INSERT INTO team_member (id, user_id, team_id, role) VALUES "
            "(1, 3, 2, 'member'), (2, 6, 1, 'member'), (3, 6, 1, 'admin'), (4, 2, 2, 'member')"))
        conn.execute(sa.text("INSERT INTO project (id, name, team_id) VALUES (1, 'p1', 1), (2, 'p2', 2)"))
        conn.execute(sa.text("INSERT INTO spider (id, name, project_id) VALUES (1, 's1', 1), (2, 's2', 2)"))
        conn.execute(sa.text(
            "INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type) VALUES "
            "(1, 2, 2, 's2', 'CRON')"))
        conn.execute(sa.text(
            "INSERT INTO audit_log (id, action, created_at) VALUES (1, 'create', :c)"), {"c": now})
    yield engine
    engine.dispose()


def _members(conn):
    return sorted(tuple(r) for r in conn.execute(sa.text("SELECT team_id, user_id, role FROM team_member")))


def test_p1_accounts_backfill(baseline_db):
    engine = baseline_db
    _upgrade(engine, "p1_accounts")
    with engine.connect() as conn:
        users = {r.username: r for r in conn.execute(sa.text(
            'SELECT username, status, is_active, is_superuser, must_change_password, token_version, '
            'failed_login_count, auth_provider FROM "user"'))}
        assert {u: (r.status, bool(r.is_superuser)) for u, r in users.items()} == {
            "admin": ("active", True), "ops": ("active", True), "dev": ("active", False),
            "self": ("active", False), "gone": ("disabled", False), "dup": ("active", False),
        }
        assert users["admin"].must_change_password and not users["ops"].must_change_password
        assert all(r.token_version == 0 and r.failed_login_count == 0 and r.auth_provider == "local"
                   for r in users.values())

        slugs = dict(conn.execute(sa.text("SELECT id, slug FROM team")).fetchall())
        assert slugs[2] == "data-team" and slugs[3] != "data-team" and slugs[1]
        assert len(set(slugs.values())) == 3

        # admin / ops：每个团队的 owner；dev：保持原归属（团队 2），user 角色 → developer；
        # self：无归属 → 默认团队 viewer；dup：重复行合并，旧值 admin → owner；gone（停用）不加入
        assert _members(conn) == sorted([
            (1, 1, "owner"), (2, 1, "owner"), (3, 1, "owner"),
            (1, 2, "owner"), (2, 2, "owner"), (3, 2, "owner"),
            (2, 3, "developer"),
            (1, 4, "viewer"),
            (1, 6, "owner"),
        ])

        assert dict(conn.execute(sa.text("SELECT id, team_id FROM spider")).fetchall()) == {1: 1, 2: 2}
        assert dict(conn.execute(sa.text("SELECT id, team_id FROM schedule")).fetchall()) == {1: 2}

        audit = conn.execute(sa.text("SELECT actor_type, result FROM audit_log WHERE id = 1")).one()
        assert tuple(audit) == ("user", "success")
        # 旧表保留
        tables = set(sa.inspect(conn).get_table_names())
        assert {"role", "user_role", "permission", "role_permission", "api_token"} <= tables


def test_p1_accounts_unique_member_constraint(baseline_db):
    engine = baseline_db
    _upgrade(engine, "p1_accounts")
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO team_member (user_id, team_id, role) VALUES (3, 2, 'viewer')"))


def test_p1_accounts_data_steps_are_idempotent(baseline_db):
    """回填函数可以重复执行：再跑一遍不会新增成员、不会改写已有结果"""
    engine = baseline_db
    _upgrade(engine, "p1_accounts")
    from alembic.script import ScriptDirectory
    module = ScriptDirectory.from_config(migrate.alembic_config()).get_revision("p1_accounts").module
    with engine.begin() as conn:
        before = _members(conn)
        module._backfill_users(conn)
        module._backfill_team_slugs(conn)
        module._normalize_team_members(conn)
        module._backfill_memberships(conn)
        module._backfill_resource_teams(conn)
        module._flag_default_admin_password(conn)
        assert _members(conn) == before


def test_p1_accounts_downgrade_roundtrip(baseline_db):
    engine = baseline_db
    _upgrade(engine, "p1_accounts")
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), "v3_baseline")
    with engine.connect() as conn:
        cols = {c["name"] for c in sa.inspect(conn).get_columns("user")}
        assert "status" not in cols and "is_active" in cols
        assert dict(conn.execute(sa.text('SELECT username, is_active FROM "user"')).fetchall())["gone"] == 0
        assert "api_token" not in sa.inspect(conn).get_table_names()
    _upgrade(engine, "p1_accounts")

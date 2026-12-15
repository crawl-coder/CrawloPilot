"""迁移 p3_params 的回填：内联 Git 凭据去重、个人 JSON 转表、凭据 host 回填、爬虫超时迁出、
调度参数新列，以及指纹幂等与 project 列条件补齐。使用独立临时 SQLite 库。"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p3", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)

_p3_spec = importlib.util.spec_from_file_location(
    "p3_params_migration", BACKEND_DIR / "alembic" / "versions" / "p3_params.py")
p3_params = importlib.util.module_from_spec(_p3_spec)
sys.modules[_p3_spec.name] = p3_params
_p3_spec.loader.exec_module(p3_params)


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _downgrade(engine, rev):
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), rev)


def _js(value):
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    return json.loads(value) if isinstance(value, str) else value


@pytest.fixture
def p3_db(tmp_path):
    from app.core.crypto import encrypt_text
    from app.services.credential_service import pack_user_credentials

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p3.sqlite'}")
    _upgrade(engine, "p3_code")  # p2_merge 结构（p3_code 占位不改变结构）
    now = "2026-01-01 00:00:00"
    enc_pw1 = encrypt_text("pw-one")
    enc_key = encrypt_text("SSH-PRIVATE-KEY")
    enc_legacy = encrypt_text("legacy-pw")
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 'A', 'a', :n)", n=now)
        x("INSERT INTO team (id, name, slug, created_at) VALUES (2, 'B', 'b', :n)", n=now)
        # user 2 有旧个人凭据（加密 JSON）
        personal_blob = pack_user_credentials({
            "auth_type": "password", "username": "bob-git", "password": "bob-pw",
            "ssh_key": "", "passphrase": "", "default_branch": "dev",
        })
        x("INSERT INTO user (id, username, email, is_superuser, git_credentials, created_at) "
          "VALUES (1, 'alice', 'a@x', 0, NULL, :n)", n=now)
        x("INSERT INTO user (id, username, email, is_superuser, git_credentials, created_at) "
          "VALUES (2, 'bob', 'b@x', 0, :blob, :n)", blob=personal_blob, n=now)
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'p1', 1)")
        x("INSERT INTO project (id, name, team_id) VALUES (2, 'p2', 2)")

        spiders = [
            # id, project, team, url, auth, user, pw, key, pass, config
            (1, 1, 1, "https://git.example.com/a.git", "password", "bot", enc_pw1, None, None,
             json.dumps({"timeout_seconds": 120, "keep": 1})),
            (2, 1, 1, "https://git.example.com/b.git", "password", "bot", enc_pw1, None, None,
             json.dumps({"timeout": "45"})),
            (3, 1, 1, "git@git.example.com:org/repo.git", "ssh", "git", None, enc_key, None,
             json.dumps({"timeout_seconds": 300})),
            (4, 1, 1, None, "password", "local", enc_pw1, None, None, json.dumps({"timeout": 0})),
            (5, 1, 1, "https://legacy.example.com/r.git", "password", None, None, None, None, None),
        ]
        for sid, pid, tid, url, auth, user, pw, key, ph, cfg in spiders:
            x("INSERT INTO spider (id, name, project_id, team_id, git_url, git_auth_type, git_username, "
              "git_password, git_ssh_key, git_passphrase, config) "
              "VALUES (:i, :n, :p, :t, :u, :a, :un, :pw, :k, :ph, :c)",
              i=sid, n=f"s{sid}", p=pid, t=tid, u=url, a=auth, un=user, pw=pw, k=key, ph=ph, c=cfg)
        x("UPDATE spider SET git_credential_id = 10 WHERE id = 5")

        # 存量共享凭据（host 为空，被 spider 5 引用，git_url 主机可回填）
        x("INSERT INTO git_credential (id, name, description, auth_type, username, password, is_active, "
          "created_by, created_at, updated_at) VALUES (10, 'legacy', NULL, 'password', 'bot', :pw, 1, 1, :n, :n)",
          pw=enc_legacy, n=now)

        legacy_json = json.dumps({
            "args": "-a old=1", "spider_args": {"d": "2026"}, "settings": {"LOG_LEVEL": "DEBUG"},
            "env": {"K": "v"},
        })
        x("INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type, retry_strategy, "
          "created_by, created_at) VALUES (1, 1, 1, 's1', 'CRON', :r, 1, :n)", r=legacy_json, n=now)
    yield engine
    engine.dispose()


def test_p3_params_backfill_and_idempotent(p3_db):
    engine = p3_db
    _upgrade(engine, "head")
    insp = sa.inspect(engine)
    assert "secret" in insp.get_table_names()
    proj_cols = {c["name"] for c in insp.get_columns("project")}
    assert {"default_settings", "default_env"} <= proj_cols
    cred_cols = {c["name"] for c in insp.get_columns("git_credential")}
    assert {"scope", "owner_user_id", "team_id", "host"} <= cred_cols

    spider_t = sa.Table("spider", sa.MetaData(), autoload_with=engine)
    cred_t = sa.Table("git_credential", sa.MetaData(), autoload_with=engine)
    sched_t = sa.Table("schedule", sa.MetaData(), autoload_with=engine)
    user_t = sa.Table("user", sa.MetaData(), autoload_with=engine)

    with engine.connect() as conn:
        spiders = {r.id: r for r in conn.execute(sa.select(spider_t))}
        creds = {r.id: r for r in conn.execute(sa.select(cred_t))}
        sched = conn.execute(sa.select(sched_t).where(sched_t.c.id == 1)).one()
        users = {r.id: r for r in conn.execute(sa.select(user_t))}

    # 1) timeout 迁出（config 保留只读）
    assert spiders[1].timeout_seconds == 120 and _js(spiders[1].config)["timeout_seconds"] == 120
    assert spiders[2].timeout_seconds == 45
    assert spiders[3].timeout_seconds == 300
    assert spiders[4].timeout_seconds == 0
    assert spiders[5].timeout_seconds is None

    # 2) 调度新列回填，retry_strategy 保持不动
    assert _js(sched.spider_args) == {"d": "2026"}
    assert _js(sched.settings) == {"LOG_LEVEL": "DEBUG"}
    assert _js(sched.env) == {"K": "v"}
    assert _js(sched.retry_strategy) == {
        "args": "-a old=1", "spider_args": {"d": "2026"},
        "settings": {"LOG_LEVEL": "DEBUG"}, "env": {"K": "v"},
    }

    # 3) 存量凭据 host 回填 + scope 默认 platform
    legacy = creds[10]
    assert legacy.scope == "platform" and legacy.host == "legacy.example.com"
    assert spiders[5].git_credential_id == 10

    # 4) 内联凭据去重：1、2 同主机+用户+密文 → 一条 scope=team；3 另一条；4 无法解析主机不迁移
    assert spiders[1].git_credential_id == spiders[2].git_credential_id
    c_inline_pw = creds[spiders[1].git_credential_id]
    assert c_inline_pw.scope == "team" and c_inline_pw.team_id == 1
    assert c_inline_pw.host == "git.example.com" and c_inline_pw.username == "bot"
    from app.core.crypto import decrypt_text
    assert decrypt_text(c_inline_pw.password) == "pw-one"
    assert spiders[3].git_credential_id != spiders[1].git_credential_id
    c_inline_ssh = creds[spiders[3].git_credential_id]
    assert c_inline_ssh.auth_type == "ssh" and c_inline_ssh.scope == "team"
    assert decrypt_text(c_inline_ssh.ssh_key) == "SSH-PRIVATE-KEY"
    assert spiders[4].git_credential_id is None  # 无法解析主机不迁移
    assert decrypt_text(spiders[1].git_password) == "pw-one"  # 内联列保留

    # 5) user.git_credentials → scope=personal 行并清空旧列
    personal = [c for c in creds.values() if c.scope == "personal"]
    assert len(personal) == 1
    p = personal[0]
    assert p.owner_user_id == 2 and p.team_id is None and p.host is None
    assert p.username == "bob-git" and decrypt_text(p.password) == "bob-pw"
    assert p.default_branch == "dev" and p.auth_type == "password"
    assert users[2].git_credentials is None
    assert users[1].git_credentials is None

    # 幂等：再次执行 backfill 不新增 / 不改写
    with engine.begin() as conn:
        stats = p3_params.backfill(conn)
    assert stats == {"spider_timeouts": 0, "schedules": 0, "credential_hosts": 0,
                     "inline_credentials": 0, "spiders_linked": 0, "personal_credentials": 0}
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(cred_t)).scalar() == len(creds)

    # downgrade → 再 upgrade 可重复执行
    _downgrade(engine, "p3_code")
    insp = sa.inspect(engine)
    assert "secret" not in insp.get_table_names()
    # project.default_settings / default_env 归 p3_code 管理，downgrade 到 p3_code 时保留
    assert "default_settings" in {c["name"] for c in insp.get_columns("project")}
    assert "default_settings" not in {c["name"] for c in insp.get_columns("spider")}
    _upgrade(engine, "head")
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(cred_t)).scalar() == len(creds)


def test_p3_params_project_columns_conditional(tmp_path):
    """另一组 p3_code 已加 project.default_settings 时，迁移只补缺失列、不报错。"""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'cond.sqlite'}")
    _upgrade(engine, "p3_code")
    # p3_code 是否已经加过这两列因合并顺序而异：只补缺失的列，模拟"旧库没有这两列"的情形
    existing = {c["name"] for c in sa.inspect(engine).get_columns("project")}
    with engine.begin() as conn:
        for col in ("default_settings", "default_env"):
            if col not in existing:
                conn.execute(sa.text(f"ALTER TABLE project ADD COLUMN {col} JSON"))
    _upgrade(engine, "head")
    cols = [c["name"] for c in sa.inspect(engine).get_columns("project")]
    assert cols.count("default_settings") == 1 and cols.count("default_env") == 1
    engine.dispose()

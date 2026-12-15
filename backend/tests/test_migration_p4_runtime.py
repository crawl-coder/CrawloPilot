"""迁移 p4_runtime：runtime 列、checkpoint_enabled / checkpoint_keep_runs / has_checkpoint 默认值与幂等。"""
import importlib.util
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p4r", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)

_m_spec = importlib.util.spec_from_file_location(
    "p4_runtime_migration", BACKEND_DIR / "alembic" / "versions" / "p4_runtime.py")
p4r = importlib.util.module_from_spec(_m_spec)
sys.modules[_m_spec.name] = p4r
_m_spec.loader.exec_module(p4r)


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _downgrade(engine, rev):
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), rev)


def _make_legacy_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p4r.sqlite'}")
    _upgrade(engine, "p4_distributed")
    now = "2026-01-01 00:00:00"
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 'A', 'a', :n)", n=now)
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'p1', 1)")
        x("INSERT INTO spider (id, name, project_id, team_id) VALUES (1, 's1', 1, 1)")
        x("INSERT INTO task_instance (id, spider_id, status, created_at) VALUES (10, 1, 'SUCCESS', :n)", n=now)
    return engine


def test_p4_runtime_upgrade_defaults_and_idempotent(tmp_path):
    engine = _make_legacy_db(tmp_path)
    _upgrade(engine)
    insp = sa.inspect(engine)
    proj_cols = {c["name"] for c in insp.get_columns("project")}
    assert "runtime" in proj_cols
    spider_cols = {c["name"] for c in insp.get_columns("spider")}
    assert {"runtime", "checkpoint_enabled", "checkpoint_keep_runs"} <= spider_cols
    ti_cols = {c["name"] for c in insp.get_columns("task_instance")}
    assert "has_checkpoint" in ti_cols

    with engine.connect() as conn:
        proj = conn.execute(sa.text("SELECT runtime FROM project WHERE id = 1")).one()
        assert proj.runtime is None
        sp = conn.execute(sa.text(
            "SELECT runtime, checkpoint_enabled, checkpoint_keep_runs FROM spider WHERE id = 1")).one()
        assert sp.runtime is None and sp.checkpoint_enabled == 0 and sp.checkpoint_keep_runs == 5
        ti = conn.execute(sa.text("SELECT has_checkpoint FROM task_instance WHERE id = 10")).one()
        assert ti.has_checkpoint == 0

    # 新写入行（只给必填列）使用默认值
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO spider (id, name, project_id) VALUES (2, 's2', 1)"))
        conn.execute(sa.text("INSERT INTO task_instance (id, spider_id, status) VALUES (11, 1, 'PENDING')"))
        sp2 = conn.execute(sa.text(
            "SELECT checkpoint_enabled, checkpoint_keep_runs FROM spider WHERE id = 2")).one()
        assert sp2.checkpoint_enabled == 0 and sp2.checkpoint_keep_runs == 5
        assert conn.execute(sa.text(
            "SELECT has_checkpoint FROM task_instance WHERE id = 11")).scalar() == 0

    # 幂等回填
    with engine.begin() as conn:
        stats = p4r.backfill(conn)
    assert stats == {"spider_checkpoint_enabled": 0, "spider_checkpoint_keep_runs": 0,
                     "task_instance_has_checkpoint": 0}


def test_p4_runtime_downgrade_and_upgrade_again(tmp_path):
    engine = _make_legacy_db(tmp_path)
    _upgrade(engine)
    _downgrade(engine, "p4_distributed")
    insp = sa.inspect(engine)
    assert "runtime" not in {c["name"] for c in insp.get_columns("project")}
    assert not ({"runtime", "checkpoint_enabled", "checkpoint_keep_runs"}
                & {c["name"] for c in insp.get_columns("spider")})
    assert "has_checkpoint" not in {c["name"] for c in insp.get_columns("task_instance")}
    _upgrade(engine)
    insp = sa.inspect(engine)
    assert "has_checkpoint" in {c["name"] for c in insp.get_columns("task_instance")}

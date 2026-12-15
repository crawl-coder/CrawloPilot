"""迁移 p5_governance：schedule.paused_reason / paused_at，升级保留存量行，可回滚再升级。"""
import importlib.util
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p5g", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _downgrade(engine, rev):
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), rev)


def _cols(engine):
    return {c["name"] for c in sa.inspect(engine).get_columns("schedule")}


def _make_p4_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p5g.sqlite'}")
    _upgrade(engine, "p4_runtime")
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 'A', 'a', '2026-01-01 00:00:00')")
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'p1', 1)")
        x("INSERT INTO schedule (id, project_id, spider_name, schedule_type, enabled) "
          "VALUES (1, 1, 's1', 'CRON', 1)")
    return engine


def test_p5_governance_adds_columns(tmp_path):
    from alembic.script import ScriptDirectory
    # p5_fixes 之后 head 不再是 p5_governance；这里只验证 p5_governance 本身
    assert ScriptDirectory.from_config(migrate.alembic_config()).get_revision("p5_governance") is not None
    engine = _make_p4_db(tmp_path)
    assert not ({"paused_reason", "paused_at"} & _cols(engine))
    _upgrade(engine, "p5_governance")
    assert {"paused_reason", "paused_at"} <= _cols(engine)
    with engine.connect() as conn:
        row = conn.execute(sa.text("SELECT enabled, paused_reason, paused_at FROM schedule WHERE id = 1")).one()
    assert row.enabled == 1 and row.paused_reason is None and row.paused_at is None


def test_p5_governance_downgrade_and_upgrade_again(tmp_path):
    engine = _make_p4_db(tmp_path)
    _upgrade(engine, "p5_governance")
    _downgrade(engine, "p4_runtime")
    assert not ({"paused_reason", "paused_at"} & _cols(engine))
    _upgrade(engine, "p5_governance")
    assert {"paused_reason", "paused_at"} <= _cols(engine)

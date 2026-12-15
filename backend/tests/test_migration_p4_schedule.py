"""迁移 p4_schedule：新列、默认值、anchor_at / next_fire_at 回填（北京时间 → UTC）、幂等与降级。"""
import importlib.util
import sys
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p4", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)

_p4_spec = importlib.util.spec_from_file_location(
    "p4_schedule_migration", BACKEND_DIR / "alembic" / "versions" / "p4_schedule.py")
p4_schedule = importlib.util.module_from_spec(_p4_spec)
sys.modules[_p4_spec.name] = p4_schedule
_p4_spec.loader.exec_module(p4_schedule)


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _downgrade(engine, rev):
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), rev)


@pytest.fixture
def p4_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p4.sqlite'}")
    _upgrade(engine, "p3_params")
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO team (id, name, slug) VALUES (1, 't', 't')"))
        conn.execute(sa.text("INSERT INTO project (id, name, team_id) VALUES (1, 'p', 1)"))
        conn.execute(sa.text("INSERT INTO spider (id, name, project_id) VALUES (1, 's', 1)"))
        rows = [
            (1, "2026-01-01 08:30:00", "2026-01-01 09:00:00"),
            (2, "2026-03-10 23:30:00", "2026-03-11 00:15:00"),  # 跨日转换
            (3, "2026-05-05 10:00:00", None),                 # 无 next_run_time
            (4, None, None),                                  # 无 created_at / next_run_time
        ]
        for sid, created, nrt in rows:
            conn.execute(sa.text(
                "INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type, "
                "created_at, next_run_time, max_concurrency) "
                "VALUES (:i, 1, 1, 's', 'CRON', :c, :n, 3)"),
                {"i": sid, "c": created, "n": nrt})
        conn.execute(sa.text(
            "INSERT INTO schedule_fire (schedule_id, outcome, message) VALUES (1, 'created', 'old')"))
    yield engine
    engine.dispose()


def test_p4_backfill_and_defaults(p4_db):
    engine = p4_db
    _upgrade(engine, "head")
    insp = sa.inspect(engine)
    sched_cols = {c["name"] for c in insp.get_columns("schedule")}
    assert {"overlap_policy", "misfire_policy", "misfire_grace_seconds", "anchor_at",
            "next_fire_at", "revision_policy", "pinned_revision_id", "max_concurrency"} <= sched_cols
    fire_cols = {c["name"] for c in insp.get_columns("schedule_fire")}
    assert "attempt" in fire_cols

    sched_t = sa.Table("schedule", sa.MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        rows = {r.id: r for r in conn.execute(sa.select(sched_t))}
        fire = conn.execute(sa.text("SELECT outcome, attempt FROM schedule_fire")).one()

    r1 = rows[1]
    assert r1.overlap_policy == "skip" and r1.misfire_policy == "skip"
    assert r1.misfire_grace_seconds == 3600 and r1.revision_policy == "follow_current"
    assert r1.pinned_revision_id is None
    assert r1.anchor_at == datetime(2026, 1, 1, 0, 30, 0)
    assert r1.next_fire_at == datetime(2026, 1, 1, 1, 0, 0)
    assert r1.next_run_time == datetime(2026, 1, 1, 9, 0, 0)  # 旧列保持北京时间
    assert r1.max_concurrency == 3  # 保留列

    r2 = rows[2]
    assert r2.anchor_at == datetime(2026, 3, 10, 15, 30, 0)
    assert r2.next_fire_at == datetime(2026, 3, 10, 16, 15, 0)

    r3 = rows[3]
    assert r3.anchor_at == datetime(2026, 5, 5, 2, 0, 0)
    assert r3.next_fire_at is None

    r4 = rows[4]
    assert r4.anchor_at is None and r4.next_fire_at is None
    assert (fire.outcome, fire.attempt) == ("created", None)

    # 幂等：再次 backfill 不重复转换 / 不覆盖已回填值
    with engine.begin() as conn:
        stats = p4_schedule.backfill(conn)
    assert stats == {"anchor_at": 0, "next_fire_at": 0}
    with engine.connect() as conn:
        again = conn.execute(sa.select(sched_t.c.anchor_at, sched_t.c.next_fire_at)
                             .where(sched_t.c.id == 1)).one()
    assert again == (datetime(2026, 1, 1, 0, 30, 0), datetime(2026, 1, 1, 1, 0, 0))


def test_p4_downgrade_drops_new_columns(p4_db):
    engine = p4_db
    _upgrade(engine, "head")
    _downgrade(engine, "p3_params")
    insp = sa.inspect(engine)
    cols = {c["name"] for c in insp.get_columns("schedule")}
    assert not (cols & {"overlap_policy", "misfire_policy", "misfire_grace_seconds", "anchor_at",
                        "next_fire_at", "revision_policy", "pinned_revision_id"})
    assert "max_concurrency" in cols
    assert "attempt" not in {c["name"] for c in insp.get_columns("schedule_fire")}
    assert "ix_schedule_next_fire_at" not in {i["name"] for i in insp.get_indexes("schedule")}
    # 再升级可重复执行，回填照常工作
    _upgrade(engine, "head")
    sched_t = sa.Table("schedule", sa.MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        row = conn.execute(sa.select(sched_t.c.next_fire_at).where(sched_t.c.id == 1)).scalar()
    assert row == datetime(2026, 1, 1, 1, 0, 0)

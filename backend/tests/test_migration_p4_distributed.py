"""迁移 p4_distributed 的回填：schedule.mode/worker_count、run_event.worker_id、幂等与 SQLite。"""
import importlib.util
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p4d", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)

_m_spec = importlib.util.spec_from_file_location(
    "p4_distributed_migration", BACKEND_DIR / "alembic" / "versions" / "p4_distributed.py")
p4d = importlib.util.module_from_spec(_m_spec)
sys.modules[_m_spec.name] = p4d
_m_spec.loader.exec_module(p4d)


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _downgrade(engine, rev):
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), rev)


def _make_legacy_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p4d.sqlite'}")
    _upgrade(engine, "p4_alerts")
    now = "2026-01-01 00:00:00"
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 'A', 'a', :n)", n=now)
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'p1', 1)")
        x("INSERT INTO spider (id, name, project_id, team_id) VALUES (1, 's1', 1, 1)")
        x("INSERT INTO task_instance (id, spider_id, status, created_at) VALUES (10, 1, 'SUCCESS', :n)", n=now)
        x("INSERT INTO run_event (id, run_id, attempt, seq, type, created_at) "
          "VALUES (1, 10, 1, 1, 'accepted', :n)", n=now)
        # 存量 schedule 行：升级后 mode 取默认 standalone，worker_count 由回填置 1
        x("INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type, created_at) "
          "VALUES (1, 1, 1, 's1', 'CRON', :n)", n=now)
    return engine


def test_p4_distributed_upgrade_backfill_and_idempotent(tmp_path):
    engine = _make_legacy_db(tmp_path)
    _upgrade(engine)
    insp = sa.inspect(engine)
    assert "cluster_connection" in insp.get_table_names()
    ti_cols = {c["name"] for c in insp.get_columns("task_instance")}
    assert {"cluster_connection_id", "project_name", "resume_from_run_id", "checkpoint_dir"} <= ti_cols
    sched_cols = {c["name"] for c in insp.get_columns("schedule")}
    assert {"mode", "worker_count"} <= sched_cols
    worker_cols = {c["name"] for c in insp.get_columns("run_worker")}
    assert {"claimed_at", "failure_class", "error_message"} <= worker_cols
    event_cols = {c["name"] for c in insp.get_columns("run_event")}
    assert "worker_id" in event_cols
    uniques = {uc["name"] for uc in insp.get_unique_constraints("run_event")}
    assert "uq_run_event_run_attempt_worker_seq" in uniques
    assert "uq_run_event_run_attempt_seq" not in uniques

    with engine.connect() as conn:
        sched = conn.execute(sa.text("SELECT mode, worker_count FROM schedule WHERE id = 1")).one()
        assert sched.mode == "standalone" and sched.worker_count == 1
        wid = conn.execute(sa.text("SELECT worker_id FROM run_event WHERE id = 1")).scalar()
        assert wid == "w0"

    # 幂等：再次执行回填不报错且不改变数据
    with engine.begin() as conn:
        stats = p4d.backfill(conn)
    assert stats["schedule_mode"] == 0 and stats["schedule_worker_count"] == 0
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT mode, worker_count FROM schedule WHERE id = 1")).one() == \
               ("standalone", 1)


def test_p4_distributed_downgrade_and_upgrade_again(tmp_path):
    engine = _make_legacy_db(tmp_path)
    _upgrade(engine)
    _downgrade(engine, "p4_alerts")
    insp = sa.inspect(engine)
    assert "cluster_connection" not in insp.get_table_names()
    assert "cluster_connection_id" not in {c["name"] for c in insp.get_columns("task_instance")}
    assert "worker_id" not in {c["name"] for c in insp.get_columns("run_event")}
    uniques = {uc["name"] for uc in insp.get_unique_constraints("run_event")}
    assert "uq_run_event_run_attempt_seq" in uniques
    _upgrade(engine)
    assert "cluster_connection_id" in {c["name"] for c in sa.inspect(engine).get_columns("task_instance")}

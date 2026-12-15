"""
迁移基线检查（V3 P1，docs/guides/migrations.md）

1. 迁移链只有一个 head，归档的旧链不被扫描；
2. 空库 `alembic upgrade head` 成功，且 upgrade 后的库结构与模型（Base.metadata）无差异
   ——等价于 `alembic check`：改了模型却没写迁移，这里会失败；
3. 设置环境变量 CRAWLOPILOT_MIGRATION_MYSQL_URL 时对 MySQL 也跑第 2 条（CI 的 migration-mysql job）；
4. scripts/migrate.py：空库 / 新链 / 存量库（旧链 alembic_version）三种状态的处理，
   存量库用"按模型建表后删改一部分 + 写入旧链 alembic_version"模拟。

这些用例各自使用独立的临时库，不使用 conftest 的测试 engine。
"""
import importlib.util
import os
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from app.core.database import Base

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate  # dataclass 需要在 sys.modules 里找到模块
_spec.loader.exec_module(migrate)

LEGACY_HEADS = ["e1f2g3h4i5j6", "z9x8c7v6b5n4"]
MYSQL_URL = os.environ.get("CRAWLOPILOT_MIGRATION_MYSQL_URL")


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _sqlite_engine(tmp_path, name="db.sqlite"):
    return sa.create_engine(f"sqlite:///{tmp_path / name}")


def _mysql_engine():
    eng = sa.create_engine(MYSQL_URL)
    # 清空测试库（只在显式提供 URL 时运行，CI 中是专用的空库）
    with eng.begin() as conn:
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS=0"))
        for name in sa.inspect(conn).get_table_names():
            conn.execute(sa.text(f"DROP TABLE `{name}`"))
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS=1"))
    return eng


_DIALECTS = [
    "sqlite",
    pytest.param("mysql", marks=pytest.mark.skipif(not MYSQL_URL, reason="未设置 CRAWLOPILOT_MIGRATION_MYSQL_URL")),
]


@pytest.fixture(params=_DIALECTS)
def new_engine(request, tmp_path):
    """new_engine() -> 一个空库的 Engine。SQLite 每次一个新文件；MySQL 清空 CI 提供的专用库。"""
    engines = []

    def _make():
        if request.param == "mysql":
            eng = _mysql_engine()
        else:
            eng = _sqlite_engine(tmp_path, f"db{len(engines)}.sqlite")
        engines.append(eng)
        return eng
    yield _make
    for eng in engines:
        eng.dispose()


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _diff(engine, metadata=Base.metadata):
    with engine.connect() as conn:
        mc = MigrationContext.configure(conn, opts={"compare_type": True})
        return compare_metadata(mc, metadata)


def _versions(engine):
    with engine.connect() as conn:
        return sorted(r[0] for r in conn.execute(sa.text("SELECT version_num FROM alembic_version")))


def _write_versions(engine, versions):
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
        for v in versions:
            conn.execute(sa.text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": v})


def _legacy_like_metadata(drop_tables=(), drop_columns=(), strip_fk_tables=(), drop_indexes=(),
                          extra_tables=(), type_overrides=None):
    """按基线结构（v3_baseline，不随模型变化）复制一份 MetaData，再删改一部分，模拟旧链建出的存量结构。

    存量库停在旧链上，结构最多与基线一致；基线之后的迁移（p1_accounts 等）由切换后的 upgrade head 执行。"""
    md = sa.MetaData()
    for table in migrate.baseline_metadata().sorted_tables:
        if table.name in drop_tables:
            continue
        cols = []
        for c in table.columns:
            if (table.name, c.name) in drop_columns:
                continue
            fks = [] if table.name in strip_fk_tables else [
                sa.ForeignKey(fk.target_fullname) for fk in c.foreign_keys
                if fk.column.table.name not in drop_tables
            ]
            col_type = (type_overrides or {}).get((table.name, c.name), c.type)
            cols.append(sa.Column(c.name, col_type, *fks, primary_key=c.primary_key,
                                  nullable=c.nullable, autoincrement=c.autoincrement))
        uniques = [sa.UniqueConstraint(*[c.name for c in uc.columns], name=uc.name)
                   for uc in table.constraints if isinstance(uc, sa.UniqueConstraint)]
        t = sa.Table(table.name, md, *cols, *uniques)
        for idx in table.indexes:
            if idx.name in drop_indexes:
                continue
            if any((table.name, c.name) in drop_columns for c in idx.columns):
                continue
            sa.Index(idx.name, *[t.c[c.name] for c in idx.columns], unique=idx.unique)
    for name, cols in extra_tables:
        sa.Table(name, md, *cols)
    return md


def _seed_rows(engine, schedule_spider_id=None):
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO team (id, name) VALUES (1, 't')"))
        conn.execute(sa.text("INSERT INTO project (id, name, team_id) VALUES (1, 'p', 1)"))
        conn.execute(sa.text("INSERT INTO spider (id, name, project_id) VALUES (1, 's', 1)"))
        conn.execute(sa.text(
            "INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type) "
            "VALUES (1, 1, :sid, 's', 'CRON')"), {"sid": schedule_spider_id or 1})


# ---------------------------------------------------------------------------
# 1) 迁移链形状
# ---------------------------------------------------------------------------
def test_single_head_and_legacy_chain_archived():
    heads = ScriptDirectory.from_config(migrate.alembic_config()).get_heads()
    assert len(heads) == 1, heads
    new, old = migrate.new_revisions(), migrate.legacy_revisions()
    assert migrate.BASELINE_REVISION in new
    assert set(LEGACY_HEADS) <= old
    assert not (new & old), "旧链版本号不能出现在当前迁移链中"


# ---------------------------------------------------------------------------
# 2) 空库 upgrade head + 与模型无差异（alembic check 等价）
# ---------------------------------------------------------------------------
def _assert_upgrade_matches_models(engine):
    _upgrade(engine)
    diff = _diff(engine)
    assert diff == [], (
        "upgrade head 后的库结构与模型不一致——模型改了却没有写迁移？"
        "按 docs/guides/migrations.md 用 autogenerate 生成迁移并人工审阅。差异：\n"
        + "\n".join(map(repr, diff))
    )


def test_upgrade_head_matches_models(new_engine):
    _assert_upgrade_matches_models(new_engine())


def test_downgrade_base_and_upgrade_again(new_engine):
    engine = new_engine()
    _upgrade(engine)
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), "base")
    assert set(sa.inspect(engine).get_table_names()) <= {"alembic_version"}
    _assert_upgrade_matches_models(engine)


def test_bigint_primary_key_autoincrements(new_engine):
    """基线的 BigInteger 主键必须能自增（SQLite 上依赖 app.core.database 的编译规则）。"""
    engine = new_engine()
    _upgrade(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO team (name, slug) VALUES ('a', 'a')"))
        conn.execute(sa.text("INSERT INTO team (name, slug) VALUES ('b', 'b')"))
        assert [r[0] for r in conn.execute(sa.text("SELECT id FROM team ORDER BY id"))] == [1, 2]


def test_baseline_metadata_matches_baseline_migration(new_engine):
    """migrate.py 用来对比存量库的"基线结构"必须与基线迁移建出的库一致。"""
    engine = new_engine()
    _upgrade(engine, migrate.BASELINE_REVISION)
    assert _diff(engine, migrate.baseline_metadata()) == []


# ---------------------------------------------------------------------------
# 3) scripts/migrate.py
# ---------------------------------------------------------------------------
def _head():
    return ScriptDirectory.from_config(migrate.alembic_config()).get_current_head()


def _quiet(_msg):
    pass


def test_migrate_empty_db_upgrades_to_head(new_engine):
    engine = new_engine()
    assert migrate.run(engine, log=_quiet) == migrate.EXIT_OK
    assert _versions(engine) == [_head()]
    assert _diff(engine) == []
    # 可重复运行
    assert migrate.run(engine, log=_quiet) == migrate.EXIT_OK
    assert _diff(engine) == []


def test_migrate_switches_legacy_db_without_drift(new_engine):
    """旧链 heads + 结构与基线一致：直接改记 alembic_version。"""
    engine = new_engine()
    migrate.baseline_metadata().create_all(engine)
    _write_versions(engine, LEGACY_HEADS)
    _seed_rows(engine)

    assert migrate.run(engine, log=_quiet) == migrate.EXIT_OK
    assert _versions(engine) == [_head()]
    assert _diff(engine) == []
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT spider_id FROM schedule WHERE id=1")).scalar() == 1


def test_migrate_switches_legacy_db_filling_safe_gaps(new_engine):
    """缺表、缺可空列、缺索引、缺外键（schedule.spider_id 等）：补齐后切换，数据保留，多出的旧表保留。"""
    engine = new_engine()
    legacy_md = _legacy_like_metadata(
        drop_tables={"login_log", "alert_record", "alert_rule"},
        drop_columns={("schedule", "deleted_at"), ("node", "protocol_version"), ("spider", "max_concurrent")},
        strip_fk_tables={"schedule"},
        drop_indexes={"ix_node_agent_token", "ix_user_email"},
        extra_tables=[("proxy_pool", [sa.Column("id", sa.Integer, primary_key=True),
                                      sa.Column("host", sa.String(64))])],
    )
    legacy_md.create_all(engine)
    _write_versions(engine, LEGACY_HEADS)
    _seed_rows(engine)

    lines = []
    assert migrate.run(engine, log=lines.append) == migrate.EXIT_OK, "\n".join(lines)
    output = "\n".join(lines)
    assert "建表 login_log" in output
    assert "补列 schedule.deleted_at" in output
    assert "建外键 schedule.spider_id → spider.id" in output
    assert "proxy_pool" in output  # 列入"保留不动"

    assert _versions(engine) == [_head()]
    insp = sa.inspect(engine)
    assert "proxy_pool" in insp.get_table_names()
    fks = {(tuple(fk["constrained_columns"]), fk["referred_table"]) for fk in insp.get_foreign_keys("schedule")}
    assert (("spider_id",), "spider") in fks
    # 与模型相比只剩多出的旧表
    remaining = _diff(engine)
    assert [d[0] for d in remaining] == ["remove_table"], remaining
    with engine.connect() as conn:
        row = conn.execute(sa.text("SELECT spider_id, deleted_at FROM schedule WHERE id=1")).one()
    assert row == (1, None)


def test_migrate_refuses_unresolvable_drift_without_changes(new_engine):
    """数据不满足外键（孤儿 spider_id）、多出不可空列：打印清单，非零退出，不做任何修改。"""
    engine = new_engine()
    legacy_md = _legacy_like_metadata(
        drop_tables={"login_log"},
        strip_fk_tables={"schedule"},
    )
    legacy_md.tables["user"].append_column(sa.Column("legacy_flag", sa.Integer, nullable=False))
    legacy_md.create_all(engine)
    _write_versions(engine, LEGACY_HEADS)
    _seed_rows(engine, schedule_spider_id=999)
    before_tables = set(sa.inspect(engine).get_table_names())

    lines = []
    assert migrate.run(engine, log=lines.append) == migrate.EXIT_UNRESOLVED
    output = "\n".join(lines)
    assert "schedule.spider_id → spider.id" in output and "1 行" in output
    assert "user.legacy_flag" in output
    # 没有任何修改：login_log 没建、版本号没变
    assert set(sa.inspect(engine).get_table_names()) == before_tables
    assert _versions(engine) == sorted(LEGACY_HEADS)

    # --check 同样只打印
    assert migrate.run(engine, check_only=True, log=_quiet) == migrate.EXIT_UNRESOLVED
    assert _versions(engine) == sorted(LEGACY_HEADS)

    # 人工确认后 --accept-unresolved：补齐能补的，跳过阻断项，完成切换
    assert migrate.run(engine, accept_unresolved=True, log=_quiet) == migrate.EXIT_OK
    assert _versions(engine) == [_head()]
    assert "login_log" in sa.inspect(engine).get_table_names()


def test_migrate_adopts_unversioned_db(new_engine):
    """有表但没有 alembic_version（早期只靠启动时 create_all 建的库）：对比后补记基线。"""
    engine = new_engine()
    _legacy_like_metadata(drop_tables={"audit_log"}).create_all(engine)
    assert migrate.run(engine, log=_quiet) == migrate.EXIT_OK
    assert _diff(engine) == []
    assert len(_versions(engine)) == 1


def test_migrate_rejects_unknown_revision(new_engine):
    engine = new_engine()
    migrate.baseline_metadata().create_all(engine)  # 旧链 heads 对应的是基线结构
    _write_versions(engine, ["ffffffffffff"])
    assert migrate.run(engine, log=_quiet) == migrate.EXIT_ERROR
    assert _versions(engine) == ["ffffffffffff"]


@pytest.mark.skipif(not MYSQL_URL, reason="未设置 CRAWLOPILOT_MIGRATION_MYSQL_URL")
def test_migrate_mysql_enum_widening_and_incompatible_enum():
    """MySQL：旧链的 taskstatus ENUM 缺 PAUSED/CANCELLED（只增不减，可自动扩充）；
    旧链的 spidertype 是大写名字、模型存小写值（不是子集，必须人工处理）。"""
    engine = _mysql_engine()
    try:
        old_task_status = sa.Enum("PENDING", "RUNNING", "SUCCESS", "FAILED", "TIMEOUT", name="taskstatus")
        _legacy_like_metadata(type_overrides={("task_instance", "status"): old_task_status}).create_all(engine)
        _write_versions(engine, LEGACY_HEADS)
        _seed_rows(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO task_instance (id, status) VALUES (1, 'SUCCESS')"))

        lines = []
        assert migrate.run(engine, log=lines.append) == migrate.EXIT_OK, "\n".join(lines)
        assert "扩充 ENUM task_instance.status" in "\n".join(lines)
        assert _diff(engine) == []
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE task_instance SET status='CANCELLED' WHERE id=1"))
            assert conn.execute(sa.text("SELECT status FROM task_instance WHERE id=1")).scalar() == "CANCELLED"
    finally:
        engine.dispose()

    engine = _mysql_engine()
    try:
        old_spider_type = sa.Enum("SCRAPY", "SELENIUM", "PLAYWRIGHT", "REQUESTS", "CUSTOM", name="spidertype")
        _legacy_like_metadata(type_overrides={("spider", "spider_type"): old_spider_type}).create_all(engine)
        _write_versions(engine, LEGACY_HEADS)
        lines = []
        assert migrate.run(engine, log=lines.append) == migrate.EXIT_UNRESOLVED
        assert "列类型不同 spider.spider_type" in "\n".join(lines)
        assert _versions(engine) == sorted(LEGACY_HEADS)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 4) V3 P1 迁移 p1_runs 的数据回填
# ---------------------------------------------------------------------------
def test_p1_runs_backfill(new_engine):
    """基线结构上造数据（含 P0 存在 stats 里的 args / env / timeout_seconds / stop_requested），
    升级到 head 后断言 trigger / scheduled_for / responses / items / errors / legacy_args / env /
    timeout_seconds / desired_state / team_id / project_id 的回填、唯一约束的 NULL 语义，以及 downgrade 写回。"""
    import json
    engine = new_engine()
    _upgrade(engine, migrate.BASELINE_REVISION)
    slot = "2026-12-01 08:00:00"
    stats_sched = json.dumps({"args": "-a k=v -s CONCURRENCY=2", "env": {"A": "1", "CRAWLOPILOT_TASK_TIMEOUT": "60"},
                              "timeout_seconds": 60, "reason": "finished"})
    stats_stop = json.dumps({"stop_requested": True, "timeout_seconds": None, "args": "", "env": None})
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO team (id, name) VALUES (7, 't')"))
        conn.execute(sa.text("INSERT INTO project (id, name, team_id) VALUES (3, 'p', 7)"))
        conn.execute(sa.text("INSERT INTO spider (id, name, project_id) VALUES (5, 's', 3)"))
        conn.execute(sa.text("INSERT INTO schedule (id, project_id, spider_id, spider_name, schedule_type) "
                             "VALUES (9, 3, 5, 's', 'CRON')"))
        ins = sa.text(
            "INSERT INTO task_instance (id, schedule_id, spider_id, expected_run_at, status, stats, "
            "pages_crawled, items_scraped, errors_count, created_at) "
            "VALUES (:id, :sch, :sp, :exp, :st, :stats, :p, :i, :e, :c)")
        rows = [
            dict(id=1, sch=9, sp=5, exp=slot, st="SUCCESS", stats=stats_sched, p=5, i=3, e=1),
            dict(id=2, sch=None, sp=5, exp=None, st="RUNNING", stats=stats_stop, p=None, i=None, e=None),
            dict(id=3, sch=9, sp=None, exp=None, st="PAUSED", stats=None, p=0, i=0, e=0),  # 爬虫已删除
            dict(id=4, sch=9, sp=5, exp=None, st="FAILED", stats=None, p=0, i=0, e=0),     # run-now
            dict(id=5, sch=None, sp=None, exp=None, st="CANCELLED", stats=json.dumps({"x": 1}), p=0, i=0, e=0),
        ]
        for r in rows:
            conn.execute(ins, {**r, "c": "2026-12-01 08:00:00"})

    _upgrade(engine)
    assert _diff(engine) == []
    ti = sa.Table("task_instance", sa.MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        got = {r.id: r for r in conn.execute(sa.select(ti).order_by(ti.c.id))}

    def js(v):
        return json.loads(v) if isinstance(v, (str, bytes)) else v

    r1 = got[1]
    assert (r1.trigger, str(r1.scheduled_for)[:19], r1.attempt) == ("schedule", slot, 1)
    assert (r1.responses, r1.items, r1.errors) == (5, 3, 1)
    assert r1.legacy_args == "-a k=v -s CONCURRENCY=2"
    assert js(r1.env) == {"A": "1"}  # Agent 超时变量不进 env，领取时按 timeout_seconds 注入
    assert r1.timeout_seconds == 60 and r1.desired_state == "run"
    assert js(r1.stats) == {"reason": "finished"}  # 运行参数迁出，只剩统计
    assert (r1.team_id, r1.project_id) == (7, 3)
    assert r1.queued_at is not None

    r2 = got[2]
    assert r2.trigger == "manual" and r2.desired_state == "stop"
    assert r2.timeout_seconds == 0  # 键存在且为 null = 不限
    assert r2.legacy_args is None and r2.env is None and r2.stats is None
    assert (r2.responses, r2.items, r2.errors) == (0, 0, 0)

    r3 = got[3]
    assert r3.desired_state == "pause" and (r3.team_id, r3.project_id) == (7, 3)  # 爬虫已删除：退回调度的项目
    assert r3.timeout_seconds is None  # 未记录
    assert got[4].trigger == "schedule" and got[4].scheduled_for is None
    assert js(got[5].stats) == {"x": 1} and got[5].team_id is None

    # 唯一约束 (schedule_id, scheduled_for, attempt)：NULL 不参与比较；同槽位同 attempt 冲突
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO task_instance (id, schedule_id, attempt) VALUES (10, 9, 1)"))
        conn.execute(sa.text("INSERT INTO task_instance (id, schedule_id, scheduled_for, attempt) "
                             "VALUES (11, 9, :s, 2)"), {"s": slot})
    with pytest.raises(sa.exc.IntegrityError):
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO task_instance (id, schedule_id, scheduled_for, attempt) "
                                 "VALUES (12, 9, :s, 1)"), {"s": slot})

    # downgrade：运行参数写回 stats，结构回到基线
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM task_instance WHERE id IN (10, 11)"))
        command.downgrade(migrate.alembic_config(conn), migrate.BASELINE_REVISION)
    with engine.connect() as conn:
        back = {r.id: js(r.stats) for r in conn.execute(sa.text("SELECT id, stats FROM task_instance"))}
    assert back[1]["args"] == "-a k=v -s CONCURRENCY=2" and back[1]["timeout_seconds"] == 60
    assert back[2]["stop_requested"] is True
    assert _diff(engine, migrate.baseline_metadata()) == []

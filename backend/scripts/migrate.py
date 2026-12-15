"""
数据库迁移与初始化（一次性执行，可重复运行）

用法（在 backend/ 目录下）：
    python scripts/migrate.py                    # 迁移 + 初始化默认数据
    python scripts/migrate.py --check            # 只检查：打印库的状态与切换计划，不做任何修改
                                                 # （p3_code 之前还会列出存量项目拆分 / 合并清单，
                                                 #   以及 team_id 为空的资源；--format json 输出 JSON）
    python scripts/migrate.py --accept-unresolved  # 存量库切换时，把无法自动处理的差异记为已知，继续切换
    python scripts/migrate.py --skip-init        # 不运行 init_db.py

docker-compose 的 migrate 服务与 start-dev.sh 都调用本脚本；任何一步失败都以非 0 退出，不吞错误。

V3 P1 起迁移只有一条链（alembic/versions，基线 `v3_baseline`，单一 head）。库的四种状态：

1. 空库（除 alembic_version 外没有表）：`alembic upgrade head`。
2. 已在新链上（alembic_version 属于 alembic/versions）：`alembic upgrade head`。
3. 存量库（alembic_version 属于归档的旧链 alembic/versions_legacy，或有表但没有 alembic_version）：
   a. 旧链：先用归档目录 `alembic upgrade heads` 把旧链走完（保留旧迁移里的数据迁移；
      已在旧链 heads 上时是空操作）；
   b. 把库结构与**基线**（v3_baseline 建出的结构，不是当前模型）对比：
      - 能安全补齐的（缺表、缺可空列、缺索引、缺外键/唯一约束且现有数据满足、MySQL ENUM 只增不减）
        列入计划；
      - 无法自动处理的（类型不同、列不可空但模型可空、多出的不可空列、索引同名不同义、
        数据不满足约束等）列入"阻断"清单；
      - 不影响运行的差异（多出的旧表、多出的可空列/普通索引/外键、注释等）列入"忽略"清单；
   c. 有阻断项时：打印清单，**不做任何修改**，以 1 退出（`--accept-unresolved` 时跳过阻断项继续）；
   d. 执行计划 → 复核 → `alembic_version` 改记为 `v3_baseline`（清掉旧链的记录）→ `upgrade head`。
4. alembic_version 里的版本两条链都不认识：以 2 退出。

最后幂等地运行 init_db.py（已存在的团队、角色、管理员会跳过）。
详见 docs/guides/migrations.md。
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field
from typing import Callable

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import sqlalchemy as sa  # noqa: E402
from alembic import command  # noqa: E402
from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.operations import Operations  # noqa: E402
from alembic.runtime.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402

# 导入 app.core.database 会注册 SQLite 方言下 BigInteger → INTEGER 的编译规则
from app.core.database import engine as app_engine  # noqa: E402
import app.models  # noqa: E402,F401  注册全部模型

BASELINE_REVISION = "v3_baseline"
ALEMBIC_INI = os.path.join(BACKEND_DIR, "alembic.ini")
LEGACY_VERSIONS_DIR = os.path.join(BACKEND_DIR, "alembic", "versions_legacy")

EXIT_OK = 0
EXIT_UNRESOLVED = 1
EXIT_ERROR = 2


# ---------------------------------------------------------------------------
# alembic 配置
# ---------------------------------------------------------------------------
def alembic_config(connection=None, *, legacy: bool = False) -> Config:
    cfg = Config(ALEMBIC_INI)
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    if legacy:
        cfg.set_main_option("version_locations", LEGACY_VERSIONS_DIR)
    cfg.attributes["configure_logger"] = False
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def _revisions(cfg: Config) -> set[str]:
    return {s.revision for s in ScriptDirectory.from_config(cfg).walk_revisions()}


def new_revisions() -> set[str]:
    return _revisions(alembic_config())


def legacy_revisions() -> set[str]:
    return _revisions(alembic_config(legacy=True))


# ---------------------------------------------------------------------------
# 基线结构：执行 v3_baseline 的 upgrade()，把 op 调用收集成 MetaData
# ---------------------------------------------------------------------------
class _BaselineCollector:
    """只实现基线迁移用到的 op：create_table / create_index / f。"""

    def __init__(self):
        self.metadata = sa.MetaData()

    @staticmethod
    def f(name):
        return name

    def create_table(self, name, *items, **kw):
        return sa.Table(name, self.metadata, *items, **kw)

    def create_index(self, name, table_name, columns, unique=False, **kw):
        table = self.metadata.tables[table_name]
        return sa.Index(name, *[table.c[c] for c in columns], unique=unique)


def baseline_metadata() -> sa.MetaData:
    """v3_baseline 建出的表结构（不随模型变化：P1 以后模型会改，但基线文件冻结）。"""
    script = ScriptDirectory.from_config(alembic_config()).get_revision(BASELINE_REVISION)
    module = script.module
    collector = _BaselineCollector()
    original = module.op
    module.op = collector
    try:
        module.upgrade()
    finally:
        module.op = original
    return collector.metadata


# ---------------------------------------------------------------------------
# 状态判定
# ---------------------------------------------------------------------------
@dataclass
class DbState:
    kind: str                      # empty / current / legacy / unversioned / unknown
    versions: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)


def detect_state(conn) -> DbState:
    insp = sa.inspect(conn)
    tables = set(insp.get_table_names())
    versions: list[str] = []
    if "alembic_version" in tables:
        versions = [r[0] for r in conn.execute(sa.text("SELECT version_num FROM alembic_version"))]
    app_tables = tables - {"alembic_version"}

    if not versions:
        return DbState("unversioned" if app_tables else "empty")

    new_revs, old_revs = new_revisions(), legacy_revisions()
    if all(v in new_revs for v in versions):
        return DbState("current", versions)
    if all(v in old_revs for v in versions):
        return DbState("legacy", versions)
    return DbState("unknown", versions, [v for v in versions if v not in new_revs and v not in old_revs])


# ---------------------------------------------------------------------------
# 结构对比与切换计划
# ---------------------------------------------------------------------------
@dataclass
class Action:
    description: str
    apply: Callable[[Operations, sa.engine.Connection], None]
    order: int


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)   # 无法自动处理（阻断）
    ignored: list[str] = field(default_factory=list)      # 不影响运行，保留原样

    @property
    def is_clean(self) -> bool:
        return not self.actions and not self.unresolved


def _compare_type(context, inspected_column, metadata_column, inspected_type, metadata_type):
    """列类型比较：ENUM 额外比较取值集合（alembic 默认比较在 MySQL 上不检查 ENUM 取值，
    旧链缺值的 ENUM 会被当成一致而漏掉扩充）；其余交给 alembic 默认逻辑（返回 None）。"""
    old_enums, new_enums = getattr(inspected_type, "enums", None), getattr(metadata_type, "enums", None)
    if old_enums is not None and new_enums is not None:
        return list(old_enums) != list(new_enums) and set(old_enums) != set(new_enums)
    return None


def _compare(conn, metadata: sa.MetaData) -> list:
    mc = MigrationContext.configure(conn, opts={"compare_type": _compare_type})
    diffs = []
    for d in compare_metadata(mc, metadata):
        if isinstance(d, list):
            diffs.extend(d)
        else:
            diffs.append(d)
    return diffs


def _name(prefix: str, table: str, cols) -> str:
    return f"{prefix}_{table}_{'_'.join(cols)}"[:64]


def _duplicate_count(conn, table: str, cols: list[str]) -> int:
    t = sa.table(table, *[sa.column(c) for c in cols])
    sub = (
        sa.select(*[t.c[c] for c in cols])
        .where(sa.and_(*[t.c[c].isnot(None) for c in cols]))
        .group_by(*[t.c[c] for c in cols])
        .having(sa.func.count() > 1)
        .subquery()
    )
    return conn.execute(sa.select(sa.func.count()).select_from(sub)).scalar() or 0


def _orphan_count(conn, table: str, col: str, ref_table: str, ref_col: str, ref_exists: bool) -> int:
    t = sa.table(table, sa.column(col))
    cond = t.c[col].isnot(None)
    if ref_exists:
        r = sa.table(ref_table, sa.column(ref_col))
        cond = sa.and_(cond, ~sa.exists().where(r.c[ref_col] == t.c[col]))
    return conn.execute(sa.select(sa.func.count()).select_from(t).where(cond)).scalar() or 0


def _enum_values(type_):
    return getattr(type_, "enums", None)


def build_plan(conn, metadata: sa.MetaData) -> Plan:
    """对比库结构与 metadata，生成切换计划（不做任何修改）。"""
    plan = Plan()
    insp = sa.inspect(conn)
    db_tables = set(insp.get_table_names())
    is_sqlite = conn.dialect.name == "sqlite"
    diffs = _compare(conn, metadata)

    added_tables = {d[1].name for d in diffs if d[0] == "add_table"}
    table_order = [t.name for t in metadata.sorted_tables]

    def existing_index_names(table):
        if table not in db_tables:
            return set()
        names = {i["name"] for i in insp.get_indexes(table)}
        names |= {u["name"] for u in insp.get_unique_constraints(table) if u.get("name")}
        return names

    for d in diffs:
        kind = d[0]

        if kind == "add_table":
            table = metadata.tables[d[1].name]
            plan.actions.append(Action(
                f"建表 {table.name}（含其索引与外键）",
                lambda op, c, t=table: t.create(c),
                order=table_order.index(table.name),   # 按依赖顺序建表
            ))

        elif kind == "remove_table":
            plan.ignored.append(f"库中多出的表 {d[1].name}（模型中没有，保留不动）")

        elif kind == "add_column":
            _, _, tname, col = d
            if col.primary_key or (not col.nullable and col.server_default is None):
                plan.unresolved.append(
                    f"缺少不可空且无默认值的列 {tname}.{col.name}（{col.type}），需人工补列并回填数据")
                continue
            new_col = sa.Column(col.name, col.type, nullable=True, server_default=col.server_default)
            plan.actions.append(Action(
                f"补列 {tname}.{col.name} {col.type}（可空）",
                lambda op, c, t=tname, nc=new_col: op.add_column(t, nc),
                order=1000,
            ))

        elif kind == "remove_column":
            _, _, tname, col = d
            if not col.nullable and col.server_default is None and not col.primary_key:
                plan.unresolved.append(
                    f"库中多出的列 {tname}.{col.name} 不可空且无默认值，应用插入数据会失败；"
                    f"需人工确认后删除该列或改为可空")
            else:
                plan.ignored.append(f"库中多出的列 {tname}.{col.name}（可空或有默认值，保留不动）")

        elif kind == "add_index":
            idx = d[1]
            tname = idx.table.name
            cols = [c.name for c in idx.columns]
            if tname in added_tables:
                continue  # 随建表一起创建
            if idx.name in existing_index_names(tname):
                plan.unresolved.append(
                    f"索引 {tname}.{idx.name} 已存在但定义与基线不同（列 {cols}，unique={bool(idx.unique)}），需人工处理")
                continue
            if idx.unique:
                dup = _duplicate_count(conn, tname, cols)
                if dup:
                    plan.unresolved.append(
                        f"无法建唯一索引 {tname}.{idx.name}{cols}：现有数据有 {dup} 组重复值，需人工清理")
                    continue
            plan.actions.append(Action(
                f"建索引 {tname}.{idx.name}{cols}{'（唯一）' if idx.unique else ''}",
                lambda op, c, n=idx.name, t=tname, cs=cols, u=bool(idx.unique): op.create_index(n, t, cs, unique=u),
                order=2000,
            ))

        elif kind == "remove_index":
            idx = d[1]
            if idx.unique:
                plan.unresolved.append(
                    f"库中多出的唯一索引 {idx.table.name}.{idx.name}{[c.name for c in idx.columns]}，"
                    f"可能拒绝应用认为合法的数据；需人工确认后删除")
            else:
                plan.ignored.append(f"库中多出的索引 {idx.table.name}.{idx.name}（保留不动）")

        elif kind == "add_constraint":
            uc = d[1]
            if not isinstance(uc, sa.UniqueConstraint):
                plan.unresolved.append(f"缺少约束 {uc!r}，需人工处理")
                continue
            tname = uc.table.name
            cols = [c.name for c in uc.columns]
            if tname in added_tables:
                continue
            dup = _duplicate_count(conn, tname, cols)
            if dup:
                plan.unresolved.append(
                    f"无法建唯一约束 {tname}{cols}：现有数据有 {dup} 组重复值，需人工清理")
                continue
            name = uc.name or _name("uq", tname, cols)

            def _add_uc(op, c, t=tname, n=name, cs=cols):
                if is_sqlite:
                    with op.batch_alter_table(t) as b:
                        b.create_unique_constraint(n, cs)
                else:
                    op.create_unique_constraint(n, t, cs)
            plan.actions.append(Action(f"建唯一约束 {tname}.{name}{cols}", _add_uc, order=2000))

        elif kind == "remove_constraint":
            uc = d[1]
            plan.unresolved.append(
                f"库中多出的约束 {uc.table.name}.{uc.name}，可能拒绝应用认为合法的数据；需人工确认后删除")

        elif kind == "add_fk":
            fk = d[1]
            tname = fk.parent.name
            cols = [c.name for c in fk.columns]
            ref_table = fk.referred_table.name
            ref_cols = [e.column.name for e in fk.elements]
            if tname in added_tables:
                continue
            if len(cols) != 1:
                plan.unresolved.append(f"缺少多列外键 {tname}{cols} → {ref_table}{ref_cols}，需人工处理")
                continue
            orphans = _orphan_count(conn, tname, cols[0], ref_table, ref_cols[0], ref_table in db_tables)
            if orphans:
                plan.unresolved.append(
                    f"无法建外键 {tname}.{cols[0]} → {ref_table}.{ref_cols[0]}：有 {orphans} 行引用了不存在的记录，"
                    f"需人工清理（置空或删除）")
                continue
            name = _name("fk", tname, cols)

            def _add_fk(op, c, t=tname, n=name, cs=cols, rt=ref_table, rc=ref_cols):
                if is_sqlite:
                    with op.batch_alter_table(t) as b:
                        b.create_foreign_key(n, rt, cs, rc)
                else:
                    op.create_foreign_key(n, t, rt, cs, rc)
            plan.actions.append(Action(
                f"建外键 {tname}.{cols[0]} → {ref_table}.{ref_cols[0]}", _add_fk, order=3000))

        elif kind == "remove_fk":
            fk = d[1]
            plan.ignored.append(
                f"库中多出的外键 {fk.parent.name}{[c.name for c in fk.columns]} → {fk.referred_table.name}（保留不动）")

        elif kind == "modify_type":
            _, _, tname, cname, kw, old_type, new_type = d
            old_enums, new_enums = _enum_values(old_type), _enum_values(new_type)
            if not is_sqlite and old_enums is not None and new_enums is not None \
                    and set(old_enums) <= set(new_enums):
                added = [v for v in new_enums if v not in old_enums]

                def _widen(op, c, t=tname, cn=cname, ot=old_type, nt=new_type, k=dict(kw)):
                    op.alter_column(
                        t, cn, type_=nt, existing_type=ot,
                        existing_nullable=k.get("existing_nullable"),
                        existing_server_default=k.get("existing_server_default"),
                        existing_comment=k.get("existing_comment"),
                    )
                plan.actions.append(Action(
                    f"扩充 ENUM {tname}.{cname}：增加 {added}（只增不减，不改已有数据）", _widen, order=1500))
            else:
                plan.unresolved.append(f"列类型不同 {tname}.{cname}：库中 {old_type!r}，基线 {new_type!r}")

        elif kind == "modify_nullable":
            _, _, tname, cname, kw, old_nullable, new_nullable = d
            if new_nullable and not old_nullable:
                plan.unresolved.append(
                    f"列 {tname}.{cname} 在库中 NOT NULL、基线中可空；应用写入 NULL 会失败，需人工改为可空")
            else:
                plan.ignored.append(f"列 {tname}.{cname} 在库中可空、基线中 NOT NULL（库更宽松，保留不动）")

        elif kind in ("modify_default", "modify_comment", "add_table_comment", "remove_table_comment"):
            plan.ignored.append(f"{kind}: {d[2] if len(d) > 2 else ''}.{d[3] if len(d) > 3 else ''}（不影响运行）")

        else:
            plan.unresolved.append(f"未识别的差异 {d!r}")

    plan.actions.sort(key=lambda a: a.order)
    return plan


def print_plan(plan: Plan, log=print) -> None:
    if plan.actions:
        log(f"[migrate] 可自动补齐的差异（{len(plan.actions)} 项）：")
        for a in plan.actions:
            log(f"    + {a.description}")
    if plan.ignored:
        log(f"[migrate] 不影响运行、保留不动的差异（{len(plan.ignored)} 项）：")
        for s in plan.ignored:
            log(f"    = {s}")
    if plan.unresolved:
        log(f"[migrate] 无法自动处理的差异（{len(plan.unresolved)} 项）：")
        for s in plan.unresolved:
            log(f"    ! {s}")
    if plan.is_clean and not plan.ignored:
        log("[migrate] 库结构与基线一致")


def apply_plan(conn, plan: Plan, log=print) -> None:
    op = Operations(MigrationContext.configure(conn))
    for a in plan.actions:
        log(f"[migrate]   执行：{a.description}")
        a.apply(op, conn)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _upgrade_head(engine, log) -> None:
    with engine.begin() as conn:
        command.upgrade(alembic_config(conn), "head")
    log("[migrate] alembic upgrade head 完成")


def switch_legacy(engine, state: DbState, *, check_only: bool, accept_unresolved: bool,
                  legacy_upgrade: bool, log=print) -> int:
    if state.kind == "legacy":
        log(f"[migrate] 存量库：alembic_version = {state.versions}（旧迁移链）")
        if legacy_upgrade and not check_only:
            log("[migrate] 用归档的旧迁移链 alembic upgrade heads（已在 heads 上时为空操作）")
            with engine.begin() as conn:
                command.upgrade(alembic_config(conn, legacy=True), "heads")
    else:
        log("[migrate] 存量库：有表但没有 alembic_version 记录")

    baseline = baseline_metadata()
    with engine.connect() as conn:
        plan = build_plan(conn, baseline)
    print_plan(plan, log)

    if check_only:
        log("[migrate] --check：未做任何修改")
        return EXIT_UNRESOLVED if plan.unresolved else EXIT_OK

    if plan.unresolved and not accept_unresolved:
        log("[migrate] 存在无法自动处理的差异，未做任何修改。处理办法见 docs/guides/migrations.md"
            "（人工修正后重跑；确认这些差异可以接受时加 --accept-unresolved）")
        return EXIT_UNRESOLVED
    if plan.unresolved:
        log("[migrate] --accept-unresolved：以上无法自动处理的差异记为已知，继续切换")

    if plan.actions:
        log("[migrate] 补齐差异")
        with engine.begin() as conn:
            apply_plan(conn, plan, log)

    # 复核：补齐后不应再有可执行项
    with engine.connect() as conn:
        recheck = build_plan(conn, baseline)
    if recheck.actions:
        log("[migrate] 复核失败：补齐后仍有差异：")
        print_plan(recheck, log)
        return EXIT_ERROR
    if recheck.unresolved and not accept_unresolved:
        print_plan(recheck, log)
        return EXIT_UNRESOLVED

    with engine.begin() as conn:
        command.stamp(alembic_config(conn), BASELINE_REVISION, purge=True)
    log(f"[migrate] alembic_version 已改记为 {BASELINE_REVISION}（旧链记录已清除）")
    _upgrade_head(engine, log)
    return EXIT_OK


# ---------------------------------------------------------------------------
# 决策 8：p3_code 之前的存量项目拆分 / 合并清单（dry-run，只读）
# ---------------------------------------------------------------------------
P3_CODE_REVISION = "p3_code"


def p3_code_pending(state: DbState) -> bool:
    """库是否还没执行 p3_code（存量项目拆分 / 合并尚未发生）。空库没有数据，视为不需要。"""
    if state.kind == "empty":
        return False
    if state.kind in ("legacy", "unversioned"):
        return True
    if state.kind != "current":
        return False
    script = ScriptDirectory.from_config(alembic_config())
    for version in state.versions:
        if any(r.revision == P3_CODE_REVISION for r in script.iterate_revisions(version, "base")):
            return False
    return True


def _format_legacy_table(plan: list, orphans: dict, log=print) -> None:
    if plan:
        log(f"[migrate] p3_code 将拆分 / 合并的存量项目（{len(plan)} 个旧项目，dry-run，未做任何修改）：")
        for item in plan:
            log(f"    旧项目 #{item['old_project_id']} {item['old_project_name']}（team_id={item['team_id']}）")
            for g in item["groups"]:
                origin = "复用原项目" if g["reuse_existing"] else "新建项目"
                source = f"git {g['git_url']} @ {g['git_ref']}" if g["source_type"] == "git" else "upload"
                spiders = ", ".join(f"{s['name']}#{s['id']}" for s in g["spiders"]) or "（无爬虫）"
                first = (f"打包第一个版本（来自爬虫 #{g['first_revision_from_spider']} 的代码目录）"
                         if g["package_first_revision"] else "不打包版本（没有可用代码目录）")
                log(f"      -> {g['project_name']}  [{origin}] 来源 {source}")
                log(f"         爬虫：{spiders}")
                log(f"         {first}")
                for m in g["missing_code_dirs"]:
                    log(f"         ! 找不到代码目录：爬虫 {m['name']}#{m['id']}（UPLOAD_DIR/{m['path']}）")
    if orphans:
        log("[migrate] team_id 为空的资源（找不到所属项目 / 团队；不会自动修改，见升级须知）：")
        labels = {"spider": "爬虫", "schedule": "调度", "run": "运行"}
        for key, info in orphans.items():
            sample = ", ".join(str(i) for i in info["sample_ids"])
            log(f"    {labels.get(key, key)}：{info['count']} 条，id 样本 [{sample}]")


def report_legacy_plan(engine, state: DbState, *, output_format: str = "table", log=print) -> dict:
    """--check 时输出：p3_code 之前的存量项目拆分清单 + team_id 为空的资源清单。返回 dict（便于测试）。"""
    from app.services.legacy_project_migration import plan_legacy_projects, plan_orphan_resources
    result = {"p3_code_pending": p3_code_pending(state), "legacy_projects": [], "orphans": {}}
    if state.kind == "empty":
        return result
    with engine.connect() as conn:
        if result["p3_code_pending"]:
            result["legacy_projects"] = plan_legacy_projects(conn)
        result["orphans"] = plan_orphan_resources(conn)
    if output_format == "json":
        import json
        log(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        _format_legacy_table(result["legacy_projects"], result["orphans"], log)
    return result


def run(engine=None, *, check_only: bool = False, accept_unresolved: bool = False,
        legacy_upgrade: bool = True, log=print, output_format: str = "table") -> int:
    engine = engine or app_engine
    with engine.connect() as conn:
        state = detect_state(conn)

    if state.kind == "unknown":
        log(f"[migrate] alembic_version 中的版本 {state.unknown} 既不属于当前迁移链也不属于旧链，"
            f"拒绝继续（是否用了更新版本的代码迁移过这个库？）")
        return EXIT_ERROR

    if state.kind in ("empty", "current"):
        if state.kind == "empty":
            log("[migrate] 空库：alembic upgrade head")
        else:
            log(f"[migrate] 当前迁移链：alembic_version = {state.versions}，alembic upgrade head")
        if check_only:
            head = ScriptDirectory.from_config(alembic_config()).get_current_head()
            log(f"[migrate] --check：head = {head}，"
                f"{'已是最新' if state.versions == [head] else '需要 upgrade head'}；未做任何修改")
            report_legacy_plan(engine, state, output_format=output_format, log=log)
            return EXIT_OK
        _upgrade_head(engine, log)
        return EXIT_OK

    code = switch_legacy(engine, state, check_only=check_only, accept_unresolved=accept_unresolved,
                         legacy_upgrade=legacy_upgrade, log=log)
    if check_only:
        report_legacy_plan(engine, state, output_format=output_format, log=log)
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CrawloPilot 数据库迁移与初始化")
    parser.add_argument("--check", action="store_true", help="只检查并打印计划，不做任何修改")
    parser.add_argument("--accept-unresolved", action="store_true",
                        help="存量库切换时跳过无法自动处理的差异，继续切换（先用 --check 看清单）")
    parser.add_argument("--skip-legacy-upgrade", action="store_true",
                        help="存量库切换前不跑旧迁移链的 upgrade heads")
    parser.add_argument("--skip-init", action="store_true", help="不运行 init_db.py")
    parser.add_argument("--format", choices=("table", "json"), default="table",
                        help="--check 时存量项目拆分清单 / team_id 为空资源清单的输出格式")
    args = parser.parse_args(argv)

    os.chdir(BACKEND_DIR)
    code = run(check_only=args.check, accept_unresolved=args.accept_unresolved,
               legacy_upgrade=not args.skip_legacy_upgrade, output_format=args.format)
    if code != EXIT_OK or args.check:
        return code

    if not args.skip_init:
        print("[migrate] 初始化默认数据（init_db.py，幂等）")
        from init_db import init_database
        init_database()

    print("[migrate] 完成")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

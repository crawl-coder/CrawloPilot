"""V3 P4: 运行环境与断点续爬（计划 5.4 / 5.7）

Revision ID: p4_runtime
Revises: p4_distributed
Create Date: 2026-12-15

结构：
- project：+ runtime（JSON，可空：项目级默认运行环境）
- spider：+ runtime（JSON，可空：爬虫级覆盖）、checkpoint_enabled（bool，默认 false）、
  checkpoint_keep_runs（int，默认 5）
- task_instance：+ has_checkpoint（bool，默认 false，终态时标明是否可续爬）

回填（幂等）：
1. spider.checkpoint_enabled 为 NULL → false；
2. spider.checkpoint_keep_runs 为 NULL → 5；
3. task_instance.has_checkpoint 为 NULL → false。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：删除新增列。
"""
import sqlalchemy as sa
from alembic import op


revision = 'p4_runtime'
down_revision = 'p4_distributed'
branch_labels = None
depends_on = None


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def _table_exists(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if _table_exists(bind, 'project') and 'runtime' not in _columns(bind, 'project'):
        with op.batch_alter_table('project', schema=None) as batch_op:
            batch_op.add_column(sa.Column('runtime', sa.JSON(), nullable=True))

    if _table_exists(bind, 'spider'):
        cols = _columns(bind, 'spider')
        new_cols = [
            ('runtime', sa.Column('runtime', sa.JSON(), nullable=True)),
            ('checkpoint_enabled', sa.Column('checkpoint_enabled', sa.Boolean(), nullable=False,
                                             server_default=sa.false())),
            ('checkpoint_keep_runs', sa.Column('checkpoint_keep_runs', sa.Integer(), nullable=False,
                                               server_default='5')),
        ]
        if any(name not in cols for name, _ in new_cols):
            with op.batch_alter_table('spider', schema=None) as batch_op:
                for name, col in new_cols:
                    if name not in cols:
                        batch_op.add_column(col)

    if _table_exists(bind, 'task_instance') and 'has_checkpoint' not in _columns(bind, 'task_instance'):
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            batch_op.add_column(sa.Column('has_checkpoint', sa.Boolean(), nullable=False,
                                          server_default=sa.false()))

    backfill(bind)


def backfill(bind) -> dict:
    """幂等回填默认值。"""
    stats = {"spider_checkpoint_enabled": 0, "spider_checkpoint_keep_runs": 0,
             "task_instance_has_checkpoint": 0}
    if _table_exists(bind, 'spider'):
        cols = _columns(bind, 'spider')
        if 'checkpoint_enabled' in cols:
            res = bind.execute(sa.text(
                "UPDATE spider SET checkpoint_enabled = :v WHERE checkpoint_enabled IS NULL"),
                {"v": False})
            stats["spider_checkpoint_enabled"] = res.rowcount or 0
        if 'checkpoint_keep_runs' in cols:
            res = bind.execute(sa.text(
                "UPDATE spider SET checkpoint_keep_runs = 5 WHERE checkpoint_keep_runs IS NULL"))
            stats["spider_checkpoint_keep_runs"] = res.rowcount or 0
    if _table_exists(bind, 'task_instance') and 'has_checkpoint' in _columns(bind, 'task_instance'):
        res = bind.execute(sa.text(
            "UPDATE task_instance SET has_checkpoint = :v WHERE has_checkpoint IS NULL"),
            {"v": False})
        stats["task_instance_has_checkpoint"] = res.rowcount or 0
    return stats


def downgrade() -> None:
    bind = op.get_bind()

    if _table_exists(bind, 'task_instance') and 'has_checkpoint' in _columns(bind, 'task_instance'):
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            batch_op.drop_column('has_checkpoint')

    if _table_exists(bind, 'spider'):
        cols = _columns(bind, 'spider')
        drop = [c for c in ('checkpoint_keep_runs', 'checkpoint_enabled', 'runtime') if c in cols]
        if drop:
            with op.batch_alter_table('spider', schema=None) as batch_op:
                for name in drop:
                    batch_op.drop_column(name)

    if _table_exists(bind, 'project') and 'runtime' in _columns(bind, 'project'):
        with op.batch_alter_table('project', schema=None) as batch_op:
            batch_op.drop_column('runtime')

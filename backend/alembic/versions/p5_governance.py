"""V3 P5: 治理与收尾——调度自动暂停原因（计划第 7 节 P5、第 8 节"旧执行器"）

Revision ID: p5_governance
Revises: p4_runtime
Create Date: 2026-12-15

结构：
- schedule：+ paused_reason（String(255)，可空：调度进程因"目标没有 Agent v1"自动暂停的原因）、
  paused_at（DateTime，可空）

不回填：升级后由调度进程（LEGACY_EXECUTORS=false 时）在启动与每 SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS
秒检查一次，自动暂停仍指向旧节点 / 没有 Agent v1 的服务器的启用调度，并写入这两列。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：删除新增列。
"""
import sqlalchemy as sa
from alembic import op


revision = 'p5_governance'
down_revision = 'p4_runtime'
branch_labels = None
depends_on = None


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def _indexes(bind, table):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {ix['name'] for ix in insp.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _columns(bind, 'schedule')
    if not cols:
        return
    new_cols = [
        ('paused_reason', sa.Column('paused_reason', sa.String(length=255), nullable=True)),
        ('paused_at', sa.Column('paused_at', sa.DateTime(), nullable=True)),
    ]
    if any(name not in cols for name, _ in new_cols):
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            for name, col in new_cols:
                if name not in cols:
                    batch_op.add_column(col)

    # task_instance.created_at 单列索引：仪表盘看全部团队时只按时间窗口过滤
    if 'ix_task_instance_created_at' not in _indexes(bind, 'task_instance'):
        op.create_index('ix_task_instance_created_at', 'task_instance', ['created_at'], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    if 'ix_task_instance_created_at' in _indexes(bind, 'task_instance'):
        op.drop_index('ix_task_instance_created_at', table_name='task_instance')
    cols = _columns(bind, 'schedule')
    drop = [c for c in ('paused_at', 'paused_reason') if c in cols]
    if drop:
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            for name in drop:
                batch_op.drop_column(name)

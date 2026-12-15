"""V3 P4: 分布式运行与死信管理（计划 4.3 / 5.2 / 6.3）

Revision ID: p4_distributed
Revises: p4_alerts
Create Date: 2026-12-15

结构：
- 新表 cluster_connection：团队级（team_id 为空 = 平台级）Redis 集群连接，redis_url_enc 为 Fernet 密文；
  唯一键 (team_id, name)。
- task_instance：+ cluster_connection_id（可空，外键 cluster_connection.id）、
  project_name（Crawlo PROJECT_NAME，可空）、resume_from_run_id（可空，断点续爬来源）、
  checkpoint_dir（可空，节点上检查点目录标识）。
- schedule：+ mode（standalone|distributed，默认 standalone）、worker_count（可空，回填 1）。
- run_worker：+ claimed_at（Worker 被服务器领取时间）。
- run_event：+ worker_id（默认 w0）；唯一键由 (run_id, attempt, seq) 改为 (run_id, attempt, worker_id, seq)。

数据回填（幂等，可重复调用 backfill）：
1. schedule.mode 为空 / NULL → standalone；
2. schedule.worker_count 为 NULL → 1；
3. run_event.worker_id 为 NULL → w0。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：删除新增表 / 列 / 约束并恢复 run_event 旧唯一键（同运行多 worker 事件会冲突，需手工清理）。
"""
import sqlalchemy as sa
from alembic import op


revision = 'p4_distributed'
down_revision = 'p4_alerts'
branch_labels = None
depends_on = None


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def _fk_names(bind, table: str, column: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {fk.get('name') for fk in insp.get_foreign_keys(table)
            if list(fk.get('constrained_columns') or []) == [column]}


def _unique_names(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {uc.get('name') for uc in insp.get_unique_constraints(table)}


def _table_exists(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _table_exists(bind, 'cluster_connection'):
        op.create_table(
            'cluster_connection',
            sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
            sa.Column('team_id', sa.BigInteger(), nullable=True),
            sa.Column('name', sa.String(length=128), nullable=False),
            sa.Column('redis_url_enc', sa.Text(), nullable=False),
            sa.Column('description', sa.String(length=512), nullable=True),
            sa.Column('is_active', sa.Boolean(), server_default=sa.true(), nullable=False),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['team_id'], ['team.id'], name='fk_cluster_connection_team_id'),
            sa.ForeignKeyConstraint(['created_by'], ['user.id'], name='fk_cluster_connection_created_by'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('team_id', 'name', name='uq_cluster_connection_team_name'),
        )

    existing = _columns(bind, 'task_instance')
    new_cols = [
        ('cluster_connection_id', sa.Column('cluster_connection_id', sa.BigInteger(), nullable=True)),
        ('project_name', sa.Column('project_name', sa.String(length=128), nullable=True)),
        ('resume_from_run_id', sa.Column('resume_from_run_id', sa.BigInteger(), nullable=True)),
        ('checkpoint_dir', sa.Column('checkpoint_dir', sa.String(length=512), nullable=True)),
    ]
    need_fk = ('cluster_connection_id' not in existing
               and not _fk_names(bind, 'task_instance', 'cluster_connection_id'))
    if any(name not in existing for name, _ in new_cols) or need_fk:
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            for name, col in new_cols:
                if name not in existing:
                    batch_op.add_column(col)
            if need_fk:
                batch_op.create_foreign_key(
                    'fk_task_instance_cluster_connection_id', 'cluster_connection',
                    ['cluster_connection_id'], ['id'])

    sched_cols = _columns(bind, 'schedule')
    sched_new = [
        ('mode', sa.Column('mode', sa.String(length=16), nullable=False, server_default='standalone')),
        ('worker_count', sa.Column('worker_count', sa.Integer(), nullable=True)),
    ]
    if any(name not in sched_cols for name, _ in sched_new):
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            for name, col in sched_new:
                if name not in sched_cols:
                    batch_op.add_column(col)

    worker_cols = _columns(bind, 'run_worker')
    worker_new = [
        ('claimed_at', sa.Column('claimed_at', sa.DateTime(), nullable=True)),
        ('failure_class', sa.Column('failure_class', sa.String(length=32), nullable=True)),
        ('error_message', sa.Column('error_message', sa.Text(), nullable=True)),
    ]
    if any(name not in worker_cols for name, _ in worker_new):
        with op.batch_alter_table('run_worker', schema=None) as batch_op:
            for name, col in worker_new:
                if name not in worker_cols:
                    batch_op.add_column(col)

    event_cols = _columns(bind, 'run_event')
    event_unique = _unique_names(bind, 'run_event')
    need_worker_col = 'worker_id' not in event_cols
    need_new_unique = 'uq_run_event_run_attempt_worker_seq' not in event_unique
    need_drop_old = 'uq_run_event_run_attempt_seq' in event_unique
    if need_worker_col or need_new_unique or need_drop_old:
        with op.batch_alter_table('run_event', schema=None) as batch_op:
            if need_worker_col:
                batch_op.add_column(sa.Column('worker_id', sa.String(length=64), nullable=False,
                                              server_default='w0'))
            # 先建新唯一键再删旧的：MySQL 的 run_event.run_id 外键依赖以 run_id 开头的索引，
            # 旧唯一键是唯一候选时不能先删（errno 1553）
            if need_new_unique:
                batch_op.create_unique_constraint(
                    'uq_run_event_run_attempt_worker_seq',
                    ['run_id', 'attempt', 'worker_id', 'seq'])
            if need_drop_old:
                batch_op.drop_constraint('uq_run_event_run_attempt_seq', type_='unique')

    backfill(bind)


def backfill(bind) -> dict:
    """幂等回填 schedule.mode / schedule.worker_count / run_event.worker_id。"""
    stats = {"schedule_mode": 0, "schedule_worker_count": 0, "run_event_worker_id": 0}
    if _table_exists(bind, 'schedule'):
        rows = bind.execute(sa.text(
            "SELECT id, mode, worker_count FROM schedule")).fetchall()
        for sid, mode, worker_count in rows:
            values = {}
            if not mode:
                values["mode"] = "standalone"
            if worker_count is None:
                values["worker_count"] = 1
            if values:
                sets = ", ".join(f"{k} = :{k}" for k in values)
                bind.execute(sa.text(f"UPDATE schedule SET {sets} WHERE id = :id"),
                             {**values, "id": sid})
                if "mode" in values:
                    stats["schedule_mode"] += 1
                if "worker_count" in values:
                    stats["schedule_worker_count"] += 1
    if _table_exists(bind, 'run_event') and 'worker_id' in _columns(bind, 'run_event'):
        res = bind.execute(sa.text("UPDATE run_event SET worker_id = 'w0' WHERE worker_id IS NULL OR worker_id = ''"))
        stats["run_event_worker_id"] = res.rowcount or 0
    return stats


def downgrade() -> None:
    bind = op.get_bind()

    event_cols = _columns(bind, 'run_event')
    event_unique = _unique_names(bind, 'run_event')
    if 'worker_id' in event_cols or 'uq_run_event_run_attempt_worker_seq' in event_unique \
            or 'uq_run_event_run_attempt_seq' not in event_unique:
        with op.batch_alter_table('run_event', schema=None) as batch_op:
            # 与 upgrade 相反的顺序同理：先恢复旧唯一键，再删新的（外键始终有可用索引）
            if 'uq_run_event_run_attempt_seq' not in event_unique:
                batch_op.create_unique_constraint('uq_run_event_run_attempt_seq',
                                                  ['run_id', 'attempt', 'seq'])
            if 'uq_run_event_run_attempt_worker_seq' in event_unique:
                batch_op.drop_constraint('uq_run_event_run_attempt_worker_seq', type_='unique')
            if 'worker_id' in event_cols:
                batch_op.drop_column('worker_id')

    worker_cols = _columns(bind, 'run_worker')
    drop_worker = [c for c in ('error_message', 'failure_class', 'claimed_at') if c in worker_cols]
    if drop_worker:
        with op.batch_alter_table('run_worker', schema=None) as batch_op:
            for name in drop_worker:
                batch_op.drop_column(name)

    sched_cols = _columns(bind, 'schedule')
    drop_sched = [c for c in ('worker_count', 'mode') if c in sched_cols]
    if drop_sched:
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            for name in drop_sched:
                batch_op.drop_column(name)

    existing = _columns(bind, 'task_instance')
    drop_cols = [c for c in ('cluster_connection_id', 'project_name', 'resume_from_run_id', 'checkpoint_dir')
                 if c in existing]
    has_fk = 'cluster_connection_id' in existing and bool(
        _fk_names(bind, 'task_instance', 'cluster_connection_id'))
    if drop_cols:
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            if has_fk:
                batch_op.drop_constraint('fk_task_instance_cluster_connection_id', type_='foreignkey')
            for name in drop_cols:
                batch_op.drop_column(name)

    if _table_exists(bind, 'cluster_connection'):
        op.drop_table('cluster_connection')

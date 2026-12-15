"""V3 P1: run 模型（task_instance 原地演进）、run_worker、schedule_fire、event_outbox、code_revision

Revision ID: p1_runs
Revises: v3_baseline
Create Date: 2026-12-15

docs/v3-refactor-plan.md 4.2 / 4.3 / 5.1 / 第 7 节 P1。

结构：
- 新表 code_revision、event_outbox、schedule_fire、run_worker；
- task_instance 加列：team_id、project_id、trigger、triggered_by、scheduled_for、retry_of_run_id、attempt、
  revision_id(→code_revision)、crawlo_version、spider_args / settings / env(JSON)、legacy_args、timeout_seconds、
  desired_state、desired_state_at、finish_reason、failure_class、exit_code、queued_at、claimed_at、
  last_heartbeat_at、requests / responses / items / errors / bytes；
- 索引 (team_id, created_at)、(status)、(spider_id, created_at)；
- 唯一约束 uq_run_schedule_slot (schedule_id, scheduled_for, attempt) 取代 uq_schedule_expected_run
  （重试沿用原任务的 scheduled_for，旧约束会挡住重试）。NULL 不参与唯一性比较（MySQL / SQLite 一致），
  所以手动运行（schedule_id 为空）、run-now（scheduled_for 为空）可以有任意多个；
- taskstatus 枚举新增 STOPPING、LOST（MySQL 原生 ENUM 需要 MODIFY；SQLite 是 VARCHAR，长度不变）。

回填（幂等，按 id 分批）：
- trigger：有 schedule_id 的为 schedule，其余 manual；scheduled_for ← expected_run_at；queued_at ← created_at；
- responses ← pages_crawled、items ← items_scraped、errors ← errors_count（旧列保留一个版本并双写）；
- project_id ← spider.project_id（爬虫已删除时退回 schedule.project_id）；team_id ← project.team_id；
- stats JSON 里的 P0 运行参数迁出：args → legacy_args（原样，不解析）、env → env（去掉 Agent 超时变量
  CRAWLOPILOT_TASK_TIMEOUT，领取时按 timeout_seconds 重新注入）、timeout_seconds → timeout_seconds
  （键存在且为 null 表示不限，记为 0；键不存在记为 NULL）、stop_requested → desired_state='stop'；
  PAUSED 的任务 desired_state='pause'。迁出后 stats 只剩统计信息（空则置 NULL）。
- 历史任务不补 run_worker 行、不补 code_revision（只有新派发的任务钉住版本）。

downgrade：把 legacy_args / env / timeout_seconds / desired_state 写回 stats，STOPPING→RUNNING（保留停止标记）、
LOST→FAILED；attempt>1 的调度任务把 expected_run_at 置空以恢复旧唯一约束；随后删列删表。
新列中的其他信息（trigger、revision_id、心跳时间等）会丢失。
"""
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'p1_runs'
down_revision: Union[str, None] = 'v3_baseline'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


OLD_STATUSES = ('PENDING', 'RUNNING', 'PAUSED', 'SUCCESS', 'FAILED', 'TIMEOUT', 'CANCELLED')
NEW_STATUSES = ('PENDING', 'RUNNING', 'PAUSED', 'STOPPING', 'SUCCESS', 'FAILED', 'TIMEOUT', 'CANCELLED', 'LOST')
AGENT_TIMEOUT_ENV = 'CRAWLOPILOT_TASK_TIMEOUT'
BATCH = 1000

# 新增列（upgrade 加、downgrade 删，顺序一致）
_NEW_COLUMNS = [
    ('team_id', lambda: sa.Column('team_id', sa.BigInteger(), nullable=True)),
    ('project_id', lambda: sa.Column('project_id', sa.BigInteger(), nullable=True)),
    ('trigger', lambda: sa.Column('trigger', sa.String(length=16), server_default='manual', nullable=False)),
    ('triggered_by', lambda: sa.Column('triggered_by', sa.BigInteger(), nullable=True)),
    ('scheduled_for', lambda: sa.Column('scheduled_for', sa.DateTime(), nullable=True)),
    ('retry_of_run_id', lambda: sa.Column('retry_of_run_id', sa.BigInteger(), nullable=True)),
    ('attempt', lambda: sa.Column('attempt', sa.Integer(), server_default='1', nullable=False)),
    ('revision_id', lambda: sa.Column('revision_id', sa.BigInteger(), nullable=True)),
    ('crawlo_version', lambda: sa.Column('crawlo_version', sa.String(length=32), nullable=True)),
    ('spider_args', lambda: sa.Column('spider_args', sa.JSON(), nullable=True)),
    ('settings', lambda: sa.Column('settings', sa.JSON(), nullable=True)),
    ('env', lambda: sa.Column('env', sa.JSON(), nullable=True)),
    ('legacy_args', lambda: sa.Column('legacy_args', sa.Text(), nullable=True)),
    ('timeout_seconds', lambda: sa.Column('timeout_seconds', sa.Integer(), nullable=True)),
    ('desired_state', lambda: sa.Column('desired_state', sa.String(length=16), server_default='run', nullable=False)),
    ('desired_state_at', lambda: sa.Column('desired_state_at', sa.DateTime(), nullable=True)),
    ('finish_reason', lambda: sa.Column('finish_reason', sa.String(length=64), nullable=True)),
    ('failure_class', lambda: sa.Column('failure_class', sa.String(length=32), nullable=True)),
    ('exit_code', lambda: sa.Column('exit_code', sa.Integer(), nullable=True)),
    ('queued_at', lambda: sa.Column('queued_at', sa.DateTime(), nullable=True)),
    ('claimed_at', lambda: sa.Column('claimed_at', sa.DateTime(), nullable=True)),
    ('last_heartbeat_at', lambda: sa.Column('last_heartbeat_at', sa.DateTime(), nullable=True)),
    ('requests', lambda: sa.Column('requests', sa.Integer(), server_default='0', nullable=True)),
    ('responses', lambda: sa.Column('responses', sa.Integer(), server_default='0', nullable=True)),
    ('items', lambda: sa.Column('items', sa.Integer(), server_default='0', nullable=True)),
    ('errors', lambda: sa.Column('errors', sa.Integer(), server_default='0', nullable=True)),
    ('bytes', lambda: sa.Column('bytes', sa.BigInteger(), server_default='0', nullable=True)),
]


def _ti():
    """数据回填用的轻量表定义（列名里有 trigger 等关键字，统一交给 SQLAlchemy 加引号）"""
    return sa.table(
        'task_instance',
        sa.column('id', sa.BigInteger()),
        sa.column('schedule_id', sa.BigInteger()),
        sa.column('spider_id', sa.BigInteger()),
        sa.column('expected_run_at', sa.DateTime()),
        sa.column('created_at', sa.DateTime()),
        sa.column('status', sa.String()),
        sa.column('stats', sa.JSON()),
        sa.column('pages_crawled', sa.Integer()),
        sa.column('items_scraped', sa.Integer()),
        sa.column('errors_count', sa.Integer()),
        sa.column('team_id', sa.BigInteger()),
        sa.column('project_id', sa.BigInteger()),
        sa.column('trigger', sa.String()),
        sa.column('scheduled_for', sa.DateTime()),
        sa.column('queued_at', sa.DateTime()),
        sa.column('responses', sa.Integer()),
        sa.column('items', sa.Integer()),
        sa.column('errors', sa.Integer()),
        sa.column('env', sa.JSON()),
        sa.column('legacy_args', sa.Text()),
        sa.column('timeout_seconds', sa.Integer()),
        sa.column('desired_state', sa.String()),
        sa.column('attempt', sa.Integer()),
    )


def _load_json(value):
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = value.decode('utf-8')
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _int_or_none(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _iter_batches(bind, query_fn):
    last_id = 0
    while True:
        rows = bind.execute(query_fn(last_id)).fetchall()
        if not rows:
            return
        yield rows
        last_id = rows[-1][0]


def _backfill(bind):
    ti = _ti()
    spider = sa.table('spider', sa.column('id', sa.BigInteger()), sa.column('project_id', sa.BigInteger()))
    schedule = sa.table('schedule', sa.column('id', sa.BigInteger()), sa.column('project_id', sa.BigInteger()))
    project = sa.table('project', sa.column('id', sa.BigInteger()), sa.column('team_id', sa.BigInteger()))

    # 1) 纯 SQL 可完成的列
    bind.execute(ti.update().values(
        trigger=sa.case((ti.c.schedule_id.isnot(None), 'schedule'), else_='manual'),
        scheduled_for=ti.c.expected_run_at,
        queued_at=ti.c.created_at,
        responses=sa.func.coalesce(ti.c.pages_crawled, 0),
        items=sa.func.coalesce(ti.c.items_scraped, 0),
        errors=sa.func.coalesce(ti.c.errors_count, 0),
    ))
    bind.execute(ti.update().where(ti.c.status == 'PAUSED').values(desired_state='pause'))

    # 2) 归属：spider → project → team（爬虫已删除时退回调度的项目）
    bind.execute(ti.update().where(ti.c.spider_id.isnot(None)).values(
        project_id=sa.select(spider.c.project_id).where(spider.c.id == ti.c.spider_id).scalar_subquery()))
    bind.execute(ti.update().where(ti.c.project_id.is_(None), ti.c.schedule_id.isnot(None)).values(
        project_id=sa.select(schedule.c.project_id).where(schedule.c.id == ti.c.schedule_id).scalar_subquery()))
    bind.execute(ti.update().where(ti.c.project_id.isnot(None)).values(
        team_id=sa.select(project.c.team_id).where(project.c.id == ti.c.project_id).scalar_subquery()))

    # 3) stats 里的 P0 运行参数迁出（Python 逐行，按 id 分批）
    def _query(last_id):
        return (sa.select(ti.c.id, ti.c.stats)
                .where(ti.c.id > last_id, ti.c.stats.isnot(None))
                .order_by(ti.c.id).limit(BATCH))

    for rows in _iter_batches(bind, _query):
        for row_id, raw in rows:
            stats = _load_json(raw)
            if not isinstance(stats, dict):
                continue
            keys = {'args', 'env', 'timeout_seconds', 'stop_requested'}
            if not keys & set(stats):
                continue
            stats = dict(stats)
            values = {}
            args = stats.pop('args', None)
            if isinstance(args, str) and args.strip():
                values['legacy_args'] = args
            env = stats.pop('env', None)
            if isinstance(env, dict):
                env = {k: v for k, v in env.items() if k != AGENT_TIMEOUT_ENV}
                if env:
                    values['env'] = env
            if 'timeout_seconds' in stats:
                t = stats.pop('timeout_seconds')
                values['timeout_seconds'] = 0 if t is None else (_int_or_none(t) or 0)
            if stats.pop('stop_requested', None):
                values['desired_state'] = 'stop'
            values['stats'] = stats or None
            bind.execute(ti.update().where(ti.c.id == row_id).values(**values))


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table('code_revision',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('project_id', sa.BigInteger(), nullable=True),
    sa.Column('spider_id', sa.BigInteger(), nullable=True),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('digest', sa.String(length=64), nullable=False),
    sa.Column('artifact_key', sa.String(length=255), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('git_commit', sa.String(length=64), nullable=True),
    sa.Column('requirements_digest', sa.String(length=64), nullable=True),
    sa.Column('status', sa.String(length=16), server_default='ready', nullable=False),
    sa.Column('created_by', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('last_used_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('spider_id', 'digest', name='uq_code_revision_spider_digest'),
    sa.UniqueConstraint('spider_id', 'seq', name='uq_code_revision_spider_seq')
    )
    op.create_index('ix_code_revision_digest', 'code_revision', ['digest'], unique=False)
    op.create_index('ix_code_revision_project_id', 'code_revision', ['project_id'], unique=False)

    op.create_table('event_outbox',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('type', sa.String(length=64), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('processed_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_event_outbox_created_at', 'event_outbox', ['created_at'], unique=False)
    op.create_index('ix_event_outbox_processed_at', 'event_outbox', ['processed_at'], unique=False)

    op.create_table('schedule_fire',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('schedule_id', sa.BigInteger(), nullable=False),
    sa.Column('scheduled_for', sa.DateTime(), nullable=True),
    sa.Column('outcome', sa.String(length=32), nullable=False),
    sa.Column('run_id', sa.BigInteger(), nullable=True),
    sa.Column('message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_schedule_fire_schedule_created', 'schedule_fire', ['schedule_id', 'created_at'], unique=False)

    # 1) 加列（只加列：SQLite 上走 ALTER TABLE ADD COLUMN，不重建表）
    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        for _name, make in _NEW_COLUMNS:
            batch_op.add_column(make())

    # 2) 数据回填
    if not op.get_context().as_sql:  # 离线生成 SQL（--sql）时跳过数据回填
        _backfill(bind)

    # 3) 约束、索引、枚举。MySQL 上按顺序执行：先建新唯一约束（schedule_id 外键需要以它为首列的索引），
    #    再删旧的 uq_schedule_expected_run；SQLite 上整个块在退出时一次性重建表。
    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        batch_op.create_unique_constraint('uq_run_schedule_slot', ['schedule_id', 'scheduled_for', 'attempt'])
        batch_op.drop_constraint('uq_schedule_expected_run', type_='unique')
        batch_op.create_index('ix_task_instance_spider_created', ['spider_id', 'created_at'], unique=False)
        batch_op.create_index('ix_task_instance_status', ['status'], unique=False)
        batch_op.create_index('ix_task_instance_team_created', ['team_id', 'created_at'], unique=False)
        batch_op.create_foreign_key('fk_task_instance_revision_id', 'code_revision', ['revision_id'], ['id'])
        batch_op.alter_column(
            'status',
            existing_type=sa.Enum(*OLD_STATUSES, name='taskstatus'),
            type_=sa.Enum(*NEW_STATUSES, name='taskstatus'),
            existing_nullable=True,
        )

    op.create_table('run_worker',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.BigInteger(), nullable=False),
    sa.Column('server_id', sa.BigInteger(), nullable=True),
    sa.Column('worker_id', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=True),
    sa.Column('exit_code', sa.Integer(), nullable=True),
    sa.Column('last_heartbeat_at', sa.DateTime(), nullable=True),
    sa.Column('log_path', sa.String(length=512), nullable=True),
    sa.Column('log_bytes', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['run_id'], ['task_instance.id'], name='fk_run_worker_run_id', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('run_id', 'worker_id', name='uq_run_worker_run_worker')
    )
    op.create_index('ix_run_worker_run_id', 'run_worker', ['run_id'], unique=False)


def _restore_stats(bind):
    """downgrade：把迁出的运行参数写回 stats，并把新状态映射回旧枚举成员"""
    ti = _ti()
    ti.append_column(sa.column('desired_state_at', sa.DateTime()))

    def _query(last_id):
        return (sa.select(ti.c.id, ti.c.stats, ti.c.legacy_args, ti.c.env, ti.c.timeout_seconds,
                          ti.c.desired_state, ti.c.status)
                .where(ti.c.id > last_id,
                       sa.or_(ti.c.legacy_args.isnot(None), ti.c.env.isnot(None),
                              ti.c.timeout_seconds.isnot(None), ti.c.desired_state == 'stop',
                              ti.c.status == 'STOPPING'))
                .order_by(ti.c.id).limit(BATCH))

    for rows in _iter_batches(bind, _query):
        for row_id, raw, args, env, timeout, desired, status in rows:
            stats = _load_json(raw)
            stats = dict(stats) if isinstance(stats, dict) else {}
            env = _load_json(env)
            if args:
                stats['args'] = args
            if isinstance(env, dict) and env:
                stats['env'] = env
            if timeout is not None:
                stats['timeout_seconds'] = timeout or None
            if desired == 'stop' or status == 'STOPPING':
                stats['stop_requested'] = True
            bind.execute(ti.update().where(ti.c.id == row_id).values(stats=stats or None))
    bind.execute(ti.update().where(ti.c.status == 'STOPPING').values(status='RUNNING'))
    bind.execute(ti.update().where(ti.c.status == 'LOST').values(status='FAILED'))
    # 旧唯一约束 (schedule_id, expected_run_at)：重试出来的调度任务（attempt>1）让出槽位
    bind.execute(ti.update().where(ti.c.attempt > 1).values(expected_run_at=None))


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index('ix_run_worker_run_id', table_name='run_worker')
    op.drop_table('run_worker')

    if not op.get_context().as_sql:
        _restore_stats(bind)

    if bind.dialect.name == 'mysql' and not op.get_context().as_sql:
        # MySQL 建 (spider_id, created_at) 索引时可能顶替了外键自动建的 spider_id 索引；
        # 删除组合索引前先补回一个以 spider_id 为首列的普通索引，否则报"needed in a foreign key constraint"
        indexes = sa.inspect(bind).get_indexes('task_instance')
        if not any(ix['column_names'][:1] == ['spider_id'] and ix['name'] != 'ix_task_instance_spider_created'
                   for ix in indexes):
            op.create_index('spider_id', 'task_instance', ['spider_id'], unique=False)

    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        batch_op.create_unique_constraint('uq_schedule_expected_run', ['schedule_id', 'expected_run_at'])
        batch_op.drop_constraint('uq_run_schedule_slot', type_='unique')
        batch_op.drop_constraint('fk_task_instance_revision_id', type_='foreignkey')
        batch_op.drop_index('ix_task_instance_team_created')
        batch_op.drop_index('ix_task_instance_status')
        batch_op.drop_index('ix_task_instance_spider_created')
        batch_op.alter_column(
            'status',
            existing_type=sa.Enum(*NEW_STATUSES, name='taskstatus'),
            type_=sa.Enum(*OLD_STATUSES, name='taskstatus'),
            existing_nullable=True,
        )
        for name, _make in reversed(_NEW_COLUMNS):
            batch_op.drop_column(name)

    op.drop_index('ix_schedule_fire_schedule_created', table_name='schedule_fire')
    op.drop_table('schedule_fire')
    op.drop_index('ix_event_outbox_processed_at', table_name='event_outbox')
    op.drop_index('ix_event_outbox_created_at', table_name='event_outbox')
    op.drop_table('event_outbox')
    op.drop_index('ix_code_revision_project_id', table_name='code_revision')
    op.drop_index('ix_code_revision_digest', table_name='code_revision')
    op.drop_table('code_revision')

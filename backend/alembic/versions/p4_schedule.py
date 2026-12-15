"""V3 P4: 调度引擎重做（计划 4.3 / 5.5）

Revision ID: p4_schedule
Revises: p3_params
Create Date: 2026-12-15

结构：
- schedule：
  + overlap_policy（skip|queue|allow，默认 skip）
  + misfire_policy（skip|run_once，默认 skip）
  + misfire_grace_seconds（Integer，默认 3600）
  + anchor_at（DateTime，间隔调度相位锚点，UTC naive，回填自 created_at）
  + next_fire_at（DateTime，下次触发时刻，UTC naive，唯一事实来源，回填自 next_run_time）
  + revision_policy（follow_current|pinned，默认 follow_current）
  + pinned_revision_id（BigInteger，可空，外键 code_revision.id）
  + 索引 ix_schedule_next_fire_at
  max_concurrency 列保留（不再使用）。
- schedule_fire：
  + attempt（Integer，可空）
  outcome 仍为字符串列，新增取值 skipped_misfire / skipped_retry / retry 等无需 DDL。

数据回填（幂等，可重复调用 backfill）：
1. anchor_at ← created_at（北京时间 naive 转 UTC naive，减 8 小时）
2. next_fire_at ← next_run_time（北京时间 naive 转 UTC naive，减 8 小时）
next_run_time 保留，由调度引擎继续同步为北京时间 naive（兼容旧界面 / 旧接口）。

两种方言（MySQL / SQLite）均可执行；downgrade 删除新增列、外键、索引与 schedule_fire.attempt。
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from alembic import op
import sqlalchemy as sa


revision = 'p4_schedule'
down_revision = 'p3_params'
branch_labels = None
depends_on = None

CN_TZ = ZoneInfo('Asia/Shanghai')
UTC = timezone.utc


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def _foreign_key_names(bind, table: str, column: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {fk.get('name') for fk in insp.get_foreign_keys(table)
            if list(fk.get('constrained_columns') or []) == [column]}


def _index_names(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {idx['name'] for idx in insp.get_indexes(table) if idx.get('name')}


def _cn_to_utc(value: datetime) -> datetime:
    """北京时间 naive → UTC naive（Asia/Shanghai 固定 UTC+8，无夏令时）"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=CN_TZ)
    return value.astimezone(UTC).replace(tzinfo=None)


def _as_datetime(value):
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode('utf-8')
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def upgrade() -> None:
    bind = op.get_bind()

    existing = _columns(bind, 'schedule')
    missing = [
        ('overlap_policy', lambda: sa.Column('overlap_policy', sa.String(length=16), nullable=False,
                                             server_default='skip')),
        ('misfire_policy', lambda: sa.Column('misfire_policy', sa.String(length=16), nullable=False,
                                             server_default='skip')),
        ('misfire_grace_seconds', lambda: sa.Column('misfire_grace_seconds', sa.Integer(), nullable=False,
                                                    server_default='3600')),
        ('anchor_at', lambda: sa.Column('anchor_at', sa.DateTime(), nullable=True)),
        ('next_fire_at', lambda: sa.Column('next_fire_at', sa.DateTime(), nullable=True)),
        ('revision_policy', lambda: sa.Column('revision_policy', sa.String(length=16), nullable=False,
                                              server_default='follow_current')),
        ('pinned_revision_id', lambda: sa.Column('pinned_revision_id', sa.BigInteger(), nullable=True)),
    ]
    fk_names = _foreign_key_names(bind, 'schedule', 'pinned_revision_id')
    need_fk = 'pinned_revision_id' not in existing and not fk_names
    if missing or need_fk:
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            for _name, factory in missing:
                if _name not in existing:
                    batch_op.add_column(factory())
            if need_fk:
                batch_op.create_foreign_key(
                    'fk_schedule_pinned_revision_id', 'code_revision',
                    ['pinned_revision_id'], ['id'])

    if 'ix_schedule_next_fire_at' not in _index_names(bind, 'schedule'):
        op.create_index('ix_schedule_next_fire_at', 'schedule', ['next_fire_at'], unique=False)

    fire_cols = _columns(bind, 'schedule_fire')
    if 'attempt' not in fire_cols:
        with op.batch_alter_table('schedule_fire', schema=None) as batch_op:
            batch_op.add_column(sa.Column('attempt', sa.Integer(), nullable=True))

    backfill(bind)


def backfill(bind) -> dict:
    """回填 anchor_at / next_fire_at（幂等）。返回统计，便于测试与报告。"""
    stats = {"anchor_at": 0, "next_fire_at": 0}
    schedule = sa.table(
        'schedule',
        sa.column('id', sa.BigInteger),
        sa.column('created_at', sa.DateTime),
        sa.column('next_run_time', sa.DateTime),
        sa.column('anchor_at', sa.DateTime),
        sa.column('next_fire_at', sa.DateTime),
    )
    rows = bind.execute(sa.select(
        schedule.c.id, schedule.c.created_at, schedule.c.next_run_time,
        schedule.c.anchor_at, schedule.c.next_fire_at,
    )).fetchall()
    for sid, created_at, next_run_time, anchor_at, next_fire_at in rows:
        values = {}
        created = _as_datetime(created_at)
        if anchor_at is None and created is not None:
            values['anchor_at'] = _cn_to_utc(created)
        nrt = _as_datetime(next_run_time)
        if next_fire_at is None and nrt is not None:
            values['next_fire_at'] = _cn_to_utc(nrt)
        if values:
            bind.execute(schedule.update().where(schedule.c.id == sid).values(**values))
            if 'anchor_at' in values:
                stats["anchor_at"] += 1
            if 'next_fire_at' in values:
                stats["next_fire_at"] += 1
    return stats


def downgrade() -> None:
    bind = op.get_bind()

    if 'ix_schedule_next_fire_at' in _index_names(bind, 'schedule'):
        op.drop_index('ix_schedule_next_fire_at', table_name='schedule')

    existing = _columns(bind, 'schedule')
    drop_cols = [name for name in ('pinned_revision_id', 'revision_policy', 'next_fire_at', 'anchor_at',
                                   'misfire_grace_seconds', 'misfire_policy', 'overlap_policy')
                 if name in existing]
    has_fk = 'pinned_revision_id' in existing and bool(
        _foreign_key_names(bind, 'schedule', 'pinned_revision_id'))
    if drop_cols:
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            if has_fk:
                batch_op.drop_constraint('fk_schedule_pinned_revision_id', type_='foreignkey')
            for name in drop_cols:
                batch_op.drop_column(name)

    if 'attempt' in _columns(bind, 'schedule_fire'):
        with op.batch_alter_table('schedule_fire', schema=None) as batch_op:
            batch_op.drop_column('attempt')

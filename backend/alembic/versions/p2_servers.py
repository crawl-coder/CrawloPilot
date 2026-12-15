"""P2 servers: server 表加 Agent 字段（协议 v1）、server_access、task_instance.server_id、run_event、run_worker 对账列

Revision ID: p2_servers
Revises: p1_accounts
Create Date: 2026-12-15

V3 P2 执行面（docs/v3-refactor-plan.md 4.4、5.2；协议见 docs/designs/agent-protocol-v1.md）。

结构：
- server：+ team_id（可空 = 全平台共享，外键 team.id）、is_local、admin_state（人设：active|draining|maintenance|disabled）、
  agent_state（心跳推导：never_enrolled|online|offline|incompatible|upgrading）、agent_id（唯一）、agent_version、
  protocol_version、boot_id、heartbeat_seq、last_heartbeat_at、token_prefix（唯一）、token_hash、prev_token_hash、
  prev_token_expires_at、enroll_token_hash（索引）、enroll_expires_at、enroll_agent_id、capabilities、slots_total、
  slots_reported、resources。
- 新表 server_access（SSH 管理通道，只建表；node 的 SSH 凭据由后续"服务器合并"迁移搬过来）。
- task_instance：+ server_id（可空，外键 server.id，索引）。
- 新表 run_event：Agent 事件去重（唯一键 run_id, attempt, seq）与流水。
- run_worker：+ command_ack（最近确认的指令 ID）、missing_reports（对账连续未上报次数）。

数据回填（幂等）：server.status = MAINTENANCE 的行 admin_state 置 maintenance（旧"维护模式"沿用为人设状态）。
不迁移 node 数据、不删除 node / container 表。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：结构可回滚；新增列与表里的数据（令牌哈希、能力快照、事件流水）丢弃，P1 代码不读这些列。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'p2_servers'
down_revision: Union[str, None] = 'p1_accounts'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('server_access',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('server_id', sa.BigInteger(), nullable=False),
    sa.Column('host', sa.String(length=256), nullable=True),
    sa.Column('port', sa.Integer(), server_default='22', nullable=False),
    sa.Column('user', sa.String(length=64), nullable=True),
    sa.Column('auth_type', sa.String(length=16), server_default='key', nullable=False),
    sa.Column('secret_enc', sa.Text(), nullable=True),
    sa.Column('host_key_fingerprint', sa.String(length=128), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['server_id'], ['server.id'], name='fk_server_access_server_id', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('server_id', name='uq_server_access_server_id')
    )
    op.create_table('run_event',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.BigInteger(), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('seq', sa.BigInteger(), nullable=False),
    sa.Column('type', sa.String(length=32), nullable=False),
    sa.Column('server_id', sa.BigInteger(), nullable=True),
    sa.Column('outcome', sa.String(length=16), nullable=True),
    sa.Column('payload', sa.JSON(), nullable=True),
    sa.Column('agent_at', sa.String(length=40), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['run_id'], ['task_instance.id'], name='fk_run_event_run_id', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('run_id', 'attempt', 'seq', name='uq_run_event_run_attempt_seq')
    )
    with op.batch_alter_table('run_worker', schema=None) as batch_op:
        batch_op.add_column(sa.Column('command_ack', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('missing_reports', sa.Integer(), server_default='0', nullable=False))

    with op.batch_alter_table('server', schema=None) as batch_op:
        batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('is_local', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('admin_state', sa.String(length=16), server_default='active', nullable=False))
        batch_op.add_column(sa.Column('agent_state', sa.String(length=16), server_default='never_enrolled', nullable=False))
        batch_op.add_column(sa.Column('agent_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('agent_version', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('protocol_version', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('boot_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('heartbeat_seq', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('last_heartbeat_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('token_prefix', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('token_hash', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('prev_token_hash', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('prev_token_expires_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('enroll_token_hash', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('enroll_expires_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('enroll_agent_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('capabilities', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('slots_total', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('slots_reported', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('resources', sa.JSON(), nullable=True))
        batch_op.create_index(batch_op.f('ix_server_enroll_token_hash'), ['enroll_token_hash'], unique=False)
        batch_op.create_index(batch_op.f('ix_server_team_id'), ['team_id'], unique=False)
        batch_op.create_unique_constraint('uq_server_agent_id', ['agent_id'])
        batch_op.create_unique_constraint('uq_server_token_prefix', ['token_prefix'])
        batch_op.create_foreign_key('fk_server_team_id', 'team', ['team_id'], ['id'])

    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        batch_op.add_column(sa.Column('server_id', sa.BigInteger(), nullable=True))
        batch_op.create_index(batch_op.f('ix_task_instance_server_id'), ['server_id'], unique=False)
        batch_op.create_foreign_key('fk_task_instance_server_id', 'server', ['server_id'], ['id'])

    # 数据：旧"维护模式"沿用为人设状态（幂等）
    server = sa.table('server', sa.column('status', sa.String()), sa.column('admin_state', sa.String()))
    op.get_bind().execute(server.update().where(server.c.status == 'MAINTENANCE').values(admin_state='maintenance'))


def downgrade() -> None:
    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        batch_op.drop_constraint('fk_task_instance_server_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_task_instance_server_id'))
        batch_op.drop_column('server_id')

    with op.batch_alter_table('server', schema=None) as batch_op:
        batch_op.drop_constraint('fk_server_team_id', type_='foreignkey')
        batch_op.drop_constraint('uq_server_token_prefix', type_='unique')
        batch_op.drop_constraint('uq_server_agent_id', type_='unique')
        batch_op.drop_index(batch_op.f('ix_server_team_id'))
        batch_op.drop_index(batch_op.f('ix_server_enroll_token_hash'))
        batch_op.drop_column('resources')
        batch_op.drop_column('slots_reported')
        batch_op.drop_column('slots_total')
        batch_op.drop_column('capabilities')
        batch_op.drop_column('enroll_agent_id')
        batch_op.drop_column('enroll_expires_at')
        batch_op.drop_column('enroll_token_hash')
        batch_op.drop_column('prev_token_expires_at')
        batch_op.drop_column('prev_token_hash')
        batch_op.drop_column('token_hash')
        batch_op.drop_column('token_prefix')
        batch_op.drop_column('last_heartbeat_at')
        batch_op.drop_column('heartbeat_seq')
        batch_op.drop_column('boot_id')
        batch_op.drop_column('protocol_version')
        batch_op.drop_column('agent_version')
        batch_op.drop_column('agent_id')
        batch_op.drop_column('agent_state')
        batch_op.drop_column('admin_state')
        batch_op.drop_column('is_local')
        batch_op.drop_column('team_id')

    with op.batch_alter_table('run_worker', schema=None) as batch_op:
        batch_op.drop_column('missing_reports')
        batch_op.drop_column('command_ack')

    op.drop_table('run_event')
    op.drop_table('server_access')

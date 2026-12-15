"""V3 P5 修复：旧 Agent 令牌只存哈希；运行暂停起点

Revision ID: p5_fixes
Revises: p5_governance
Create Date: 2026-12-15

结构：
- node：+ agent_token_hash（String(64)，可空，索引 ix_node_agent_token_hash）——旧 Agent 令牌的 SHA-256 hex
  （与 Agent v1 ``server.token_hash`` 同算法，``services/agent_v1.sha256_hex``）。
- task_instance：+ paused_at（DateTime，可空）——本次进入 PAUSED 的时间，``RUN_PAUSE_MAX_SECONDS`` 的起点。

数据：
- 回填 ``node.agent_token_hash = sha256(agent_token)``，随后**清空明文列** ``node.agent_token``
  （列与索引保留，3.1 删除）。旧 Agent 继续用原令牌即可通过鉴权（接口改为比对哈希）。
- 已处于 PAUSED 的运行：``paused_at`` 回填为 ``desired_state_at``（用户请求暂停的时间），没有则为迁移时刻。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table；哈希在 Python 里算，不依赖数据库函数）。

downgrade：删除新增列与索引。**明文令牌无法恢复**——downgrade 后旧 Agent 节点的令牌列为空，
旧接口鉴权全部失败，需要在节点页对每个旧 Agent 节点"轮换令牌"并把新令牌配置到 Agent 上。
"""
import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op


revision = 'p5_fixes'
down_revision = 'p5_governance'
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


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()

    node_cols = _columns(bind, 'node')
    if node_cols:
        if 'agent_token_hash' not in node_cols:
            with op.batch_alter_table('node', schema=None) as batch_op:
                batch_op.add_column(sa.Column('agent_token_hash', sa.String(length=64), nullable=True))
        if 'ix_node_agent_token_hash' not in _indexes(bind, 'node'):
            op.create_index('ix_node_agent_token_hash', 'node', ['agent_token_hash'], unique=False)
        # 回填哈希并清空明文（逐行在 Python 里算 SHA-256，两种方言一致）
        node = sa.table('node', sa.column('id', sa.BigInteger), sa.column('agent_token', sa.String),
                        sa.column('agent_token_hash', sa.String))
        rows = bind.execute(sa.select(node.c.id, node.c.agent_token)
                            .where(node.c.agent_token.isnot(None))).fetchall()
        for rid, token in rows:
            token = (token or '').strip()
            bind.execute(node.update().where(node.c.id == rid).values(
                agent_token_hash=_sha256_hex(token) if token else None, agent_token=None))

    ti_cols = _columns(bind, 'task_instance')
    if ti_cols and 'paused_at' not in ti_cols:
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            batch_op.add_column(sa.Column('paused_at', sa.DateTime(), nullable=True))
        # 库内时间统一为北京时间 naive（app.core.time_utils.cn_now）
        now = datetime.now(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
        ti = sa.table('task_instance', sa.column('status', sa.String), sa.column('paused_at', sa.DateTime),
                      sa.column('desired_state_at', sa.DateTime))
        bind.execute(ti.update().where(ti.c.status == 'PAUSED').values(
            paused_at=sa.func.coalesce(ti.c.desired_state_at, now)))


def downgrade() -> None:
    bind = op.get_bind()
    if 'paused_at' in _columns(bind, 'task_instance'):
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            batch_op.drop_column('paused_at')
    if 'ix_node_agent_token_hash' in _indexes(bind, 'node'):
        op.drop_index('ix_node_agent_token_hash', table_name='node')
    if 'agent_token_hash' in _columns(bind, 'node'):
        # 明文已在 upgrade 时清空，无法恢复：旧 Agent 节点需要重新轮换令牌
        with op.batch_alter_table('node', schema=None) as batch_op:
            batch_op.drop_column('agent_token_hash')

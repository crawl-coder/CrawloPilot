"""V3 发版后补修：运行的密钥值快照

- task_instance：+ secret_values_enc（Text，可空）——Agent 领取运行时把 env 中 ``secret:<name>`` 解析出的值
  加密（Fernet，与密钥表同一把 CREDENTIAL_ENCRYPTION_KEY）保存为 JSON 列表；日志查询 / 下载 / SSE 输出时
  按"快照 + 当前值"打码。修复：密钥轮换或删除后，历史运行日志里的旧值以明文显示。
- 不回填：迁移前领取的运行没有快照，仍按密钥当前值打码（与之前行为相同）。

downgrade：删除该列（快照丢失，旧运行回到只按当前值打码）。
"""
import sqlalchemy as sa
from alembic import op

revision = 'p5_secret_snapshot'
down_revision = 'p5_fixes'
branch_labels = None
depends_on = None


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if 'secret_values_enc' not in _columns(bind, 'task_instance'):
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            batch_op.add_column(sa.Column('secret_values_enc', sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if 'secret_values_enc' in _columns(bind, 'task_instance'):
        with op.batch_alter_table('task_instance', schema=None) as batch_op:
            batch_op.drop_column('secret_values_enc')

"""P3 code: 项目代码源 / 按项目代码版本 / 版本发布事件 / 后台作业 / 爬虫发现字段 / 存量数据迁移

Revision ID: p3_code
Revises: p2_merge
Create Date: 2026-12-15

V3 P3（docs/v3-refactor-plan.md 4.2、6.2、7 节 P3、第 8 节）。

结构：
- project：+ source_type（git|upload）、git_ref、git_credential_id(→git_credential)、subdir、auto_sync、
  current_revision_id(→code_revision，发布指针)、default_settings、default_env（git_url 已有）。
- code_revision：按项目编号：project_id 非空、唯一键 (project_id, digest)、(project_id, seq)
  （删除旧的 (spider_id, digest)、(spider_id, seq)）；spider_id 保留可空列供历史；
  + message、python_version、crawlo_version、spiders(JSON)、check_result(JSON)、build_log；status 扩展到 failed。
- spider：+ module、class_name、missing、enabled；entry_file / spider_name 保留列不删。
- 新表 revision_event（publish / rollback / sync / upload）与 project_job（sync / build 后台作业）。
- 删除旧表 project_version、environment_config（P0 起代码已无读写）；deploy / container 对 project_version 的
  外键一并移除（表保留到 3.1）。

数据迁移（幂等，见 app/services/legacy_project_migration.migrate_legacy_projects）：
- 同一旧项目下 git_url + git_branch 相同的爬虫合并为一个 V3 项目；其余各拆一个新项目（旧项目名/爬虫名）；
  第一个分组复用原项目行；爬虫行原地保留，调度 / 历史任务的 project_id 跟随；
- 每个爬虫代码目录当前内容打包为 version（source=migrated，git 型记录 HEAD commit），设为项目当前版本；
- P1 按爬虫的旧 code_revision 行改挂到新项目并重新编号 seq、同项目同 digest 去重（任务引用改指保留行）。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：删除新增表 / 列 / 约束，恢复旧唯一键与 project_version / environment_config 空表；
拆分出的项目与迁移数据不反向合并。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.services.legacy_project_migration import migrate_legacy_projects  # noqa: F401  供测试单独调用


# revision identifiers, used by Alembic.
revision: str = 'p3_code'
down_revision: Union[str, None] = 'p2_merge'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_unique(bind, table: str, name: str) -> bool:
    try:
        return any(uc.get("name") == name for uc in sa.inspect(bind).get_unique_constraints(table))
    except Exception:
        return False


def _drop_fks_to_table(table: str, target: str) -> None:
    """删除 table 上指向 target 的外键（SQLite 基线里外键未命名，用 naming_convention 命名后删除）"""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    fks = [fk for fk in insp.get_foreign_keys(table) if fk.get("referred_table") == target]
    for fk in fks:
        name = fk.get("name")
        cols = fk.get("constrained_columns") or []
        if name:
            with op.batch_alter_table(table, schema=None) as batch_op:
                batch_op.drop_constraint(name, type_="foreignkey")
            continue
        col = cols[0] if cols else "version_id"
        convention = {
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        }
        gen_name = f"fk_{table}_{col}_{target}"
        with op.batch_alter_table(table, schema=None, naming_convention=convention) as batch_op:
            batch_op.drop_constraint(gen_name, type_="foreignkey")


def upgrade() -> None:
    bind = op.get_bind()

    # ------------------------------------------------------------------ 新表
    op.create_table(
        'revision_event',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.BigInteger(), nullable=False),
        sa.Column('from_revision_id', sa.BigInteger(), nullable=True),
        sa.Column('to_revision_id', sa.BigInteger(), nullable=True),
        sa.Column('action', sa.String(length=16), nullable=False),
        sa.Column('actor', sa.String(length=128), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['from_revision_id'], ['code_revision.id'],
                                name='fk_revision_event_from_revision_id'),
        sa.ForeignKeyConstraint(['project_id'], ['project.id'],
                                name='fk_revision_event_project_id', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['to_revision_id'], ['code_revision.id'],
                                name='fk_revision_event_to_revision_id'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_revision_event_project_created', 'revision_event', ['project_id', 'created_at'],
                    unique=False)

    op.create_table(
        'project_job',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.BigInteger(), nullable=False),
        sa.Column('type', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('params', sa.JSON(), nullable=True),
        sa.Column('log', sa.Text(), nullable=True),
        sa.Column('message', sa.String(length=512), nullable=True),
        sa.Column('revision_id', sa.BigInteger(), nullable=True),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['project.id'],
                                name='fk_project_job_project_id', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['revision_id'], ['code_revision.id'],
                                name='fk_project_job_revision_id'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_project_job_project_created', 'project_job', ['project_id', 'created_at'], unique=False)

    # ------------------------------------------------------------------ project 加列
    with op.batch_alter_table('project', schema=None) as batch_op:
        batch_op.add_column(sa.Column('source_type', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('git_ref', sa.String(length=128), server_default='main', nullable=False))
        batch_op.add_column(sa.Column('git_credential_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('subdir', sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column('auto_sync', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('current_revision_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('default_settings', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('default_env', sa.JSON(), nullable=True))
        batch_op.create_index(batch_op.f('ix_project_git_credential_id'), ['git_credential_id'], unique=False)
        batch_op.create_foreign_key('fk_project_git_credential_id', 'git_credential',
                                    ['git_credential_id'], ['id'])

    # ------------------------------------------------------------------ spider 加列
    with op.batch_alter_table('spider', schema=None) as batch_op:
        batch_op.add_column(sa.Column('module', sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column('class_name', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('missing', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('enabled', sa.Boolean(), server_default=sa.true(), nullable=False))

    # ------------------------------------------------------------------ code_revision 加列 / 删旧唯一键
    with op.batch_alter_table('code_revision', schema=None) as batch_op:
        batch_op.add_column(sa.Column('message', sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column('python_version', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('crawlo_version', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('spiders', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('check_result', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('build_log', sa.Text(), nullable=True))
        for name in ('uq_code_revision_spider_digest', 'uq_code_revision_spider_seq'):
            if _has_unique(bind, 'code_revision', name):
                batch_op.drop_constraint(name, type_='unique')

    # ------------------------------------------------------------------ 数据迁移（幂等）
    migrate_legacy_projects(bind)

    # ------------------------------------------------------------------ code_revision 约束（迁移后）
    with op.batch_alter_table('code_revision', schema=None) as batch_op:
        batch_op.alter_column('project_id', existing_type=sa.BigInteger(), nullable=False)
        batch_op.create_unique_constraint('uq_code_revision_project_digest', ['project_id', 'digest'])
        batch_op.create_unique_constraint('uq_code_revision_project_seq', ['project_id', 'seq'])

    # ------------------------------------------------------------------ project 约束（迁移后）
    with op.batch_alter_table('project', schema=None) as batch_op:
        batch_op.alter_column('source_type', existing_type=sa.String(length=16),
                              nullable=False, server_default='upload')
        batch_op.create_foreign_key('fk_project_current_revision_id', 'code_revision',
                                    ['current_revision_id'], ['id'])

    # ------------------------------------------------------------------ 删除旧表 project_version / environment_config
    _drop_fks_to_table('deploy', 'project_version')
    _drop_fks_to_table('container', 'project_version')
    op.drop_table('environment_config')
    op.drop_table('project_version')


def downgrade() -> None:
    bind = op.get_bind()

    # 重建旧表（空表，结构同 v3_baseline）
    op.create_table(
        'environment_config',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.BigInteger(), nullable=False),
        sa.Column('env_name', sa.String(length=32), nullable=False),
        sa.Column('config', sa.JSON(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['project.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'project_version',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.BigInteger(), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.Column('package_url', sa.String(length=512), nullable=True),
        sa.Column('config_snapshot', sa.JSON(), nullable=True),
        sa.Column('image_tag', sa.String(length=128), nullable=True),
        sa.Column('status', sa.Enum('BUILDING', 'READY', 'DEPLOYED', name='projectversionstatus'),
                  nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['project.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_project_version_version'), 'project_version', ['version'], unique=False)

    # 删除新约束 / 表
    with op.batch_alter_table('project', schema=None) as batch_op:
        batch_op.drop_constraint('fk_project_current_revision_id', type_='foreignkey')
        batch_op.alter_column('source_type', existing_type=sa.String(length=16), nullable=True,
                              server_default=None)
    with op.batch_alter_table('code_revision', schema=None) as batch_op:
        if _has_unique(bind, 'code_revision', 'uq_code_revision_project_digest'):
            batch_op.drop_constraint('uq_code_revision_project_digest', type_='unique')
        if _has_unique(bind, 'code_revision', 'uq_code_revision_project_seq'):
            batch_op.drop_constraint('uq_code_revision_project_seq', type_='unique')
        batch_op.alter_column('project_id', existing_type=sa.BigInteger(), nullable=True)

    op.drop_index('ix_project_job_project_created', table_name='project_job')
    op.drop_table('project_job')
    op.drop_index('ix_revision_event_project_created', table_name='revision_event')
    op.drop_table('revision_event')

    with op.batch_alter_table('code_revision', schema=None) as batch_op:
        batch_op.create_unique_constraint('uq_code_revision_spider_digest', ['spider_id', 'digest'])
        batch_op.create_unique_constraint('uq_code_revision_spider_seq', ['spider_id', 'seq'])
        for col in ('build_log', 'check_result', 'spiders', 'crawlo_version', 'python_version', 'message'):
            batch_op.drop_column(col)

    with op.batch_alter_table('spider', schema=None) as batch_op:
        for col in ('enabled', 'missing', 'class_name', 'module'):
            batch_op.drop_column(col)

    with op.batch_alter_table('project', schema=None) as batch_op:
        _drop_fk_if_exists(batch_op, bind, 'project', 'fk_project_git_credential_id')
        _drop_index_if_exists(batch_op, bind, 'project', 'ix_project_git_credential_id')
        for col in ('default_env', 'default_settings', 'current_revision_id', 'auto_sync', 'subdir',
                    'git_credential_id', 'git_ref', 'source_type'):
            batch_op.drop_column(col)

    # 恢复 deploy / container 对 project_version 的外键（结构回到 p2_merge 之前）
    for table in ('deploy', 'container'):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.create_foreign_key(f'fk_{table}_version_id_project_version', 'project_version',
                                        ['version_id'], ['id'])


def _drop_fk_if_exists(batch_op, bind, table: str, name: str) -> None:
    names = {fk.get("name") for fk in sa.inspect(bind).get_foreign_keys(table)}
    if name in names:
        batch_op.drop_constraint(name, type_='foreignkey')


def _drop_index_if_exists(batch_op, bind, table: str, name: str) -> None:
    names = {ix.get("name") for ix in sa.inspect(bind).get_indexes(table)}
    if name in names:
        batch_op.drop_index(name)

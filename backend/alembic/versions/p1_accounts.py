"""P1 accounts & governance: user status / superuser / token_version, team roles, api_token, audit & login log columns

Revision ID: p1_accounts
Revises: v3_baseline
Create Date: 2026-12-15

V3 P1 账号与治理（docs/v3-refactor-plan.md 4.1 / 6.1 / 第 8 节）。

结构：
- user：+ status(active|disabled|pending)、is_superuser、token_version、must_change_password、
  password_changed_at、last_login_at、failed_login_count、locked_until、auth_provider、external_id；
  password_hash 改为可空。is_active 保留一个版本（由 status 同步），下一版删除。
- team：+ slug（唯一，回填）、created_by、archived_at。
- team_member：role 改为枚举 owner|maintainer|developer|viewer；+ invited_by；唯一键 (team_id, user_id)。
- 新表 api_token。
- audit_log：+ actor_type、token_id、team_id、result、changes、request_id；action 加长到 64；四个索引。
- login_log：+ method、failure_code、token_id；索引 (user_id, login_at)。
- spider、schedule：+ team_id（可空、索引、外键 team.id），从 project 回填。
  （task_instance.team_id 由运行记录那组的迁移添加。）
- 旧表 role / user_role / permission / role_permission 本版保留不删，下一版删除。

数据回填（幂等，可重复执行）：
1. status 由 is_active 生成（NULL 视为启用）。
2. 拥有 role.name='admin' 的用户 → is_superuser = true。
3. 团队 slug：由名称生成（只保留 ASCII 字母数字与连字符），冲突或为空时用 team-<id>。
4. team_member：旧值 admin → owner，其余按用户的旧全局角色：admin → owner、user → developer、无角色 → viewer；
   同一 (team_id, user_id) 的重复行只保留角色最高的一行。
5. 启用的用户加入团队（见 _backfill_memberships 的说明）：平台管理员加入每个团队并为 owner；
   其他用户已有团队归属的保持原归属，没有任何团队归属的加入默认团队（最早创建的团队），
   与 P0 的过渡规则（无团队用户视为默认团队成员）得到的可见范围完全一致。
   角色：admin → owner，user → developer，无角色 → viewer。
6. spider / schedule 的 team_id 从 project 回填。
7. 平台管理员的密码哈希若仍对应 admin123（bcrypt 校验），置 must_change_password。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：结构可回滚；team_member.role 退回 VARCHAR(32) 后保留新角色值（owner/maintainer/...），
P0 代码不读该列的值，不影响运行。新增列里的数据（token、审计扩展字段等）在 downgrade 时丢弃。
"""
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'p1_accounts'
down_revision: Union[str, None] = 'p1_runs'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


TEAM_ROLES = ('owner', 'maintainer', 'developer', 'viewer')
_ROLE_RANK = {'viewer': 0, 'developer': 1, 'maintainer': 2, 'owner': 3}
USER_STATUSES = ('active', 'disabled', 'pending')


def upgrade() -> None:
    # ------------------------------------------------------------------ 结构：新增列（都可空或带默认值）
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('status', sa.Enum(*USER_STATUSES, name='userstatus'),
                                      nullable=False, server_default='active'))
        batch_op.add_column(sa.Column('is_superuser', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('token_version', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('must_change_password', sa.Boolean(), nullable=False,
                                      server_default=sa.false()))
        batch_op.add_column(sa.Column('password_changed_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('last_login_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('failed_login_count', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('locked_until', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('auth_provider', sa.String(length=32), nullable=False,
                                      server_default='local'))
        batch_op.add_column(sa.Column('external_id', sa.String(length=128), nullable=True))
        batch_op.alter_column('password_hash', existing_type=sa.String(length=256), nullable=True)

    with op.batch_alter_table('team', schema=None) as batch_op:
        batch_op.add_column(sa.Column('slug', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('created_by', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('archived_at', sa.DateTime(), nullable=True))
        batch_op.create_foreign_key('fk_team_created_by', 'user', ['created_by'], ['id'])

    with op.batch_alter_table('team_member', schema=None) as batch_op:
        batch_op.add_column(sa.Column('invited_by', sa.BigInteger(), nullable=True))
        batch_op.create_foreign_key('fk_team_member_invited_by', 'user', ['invited_by'], ['id'])

    op.create_table(
        'api_token',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('team_id', sa.BigInteger(), nullable=True),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('prefix', sa.String(length=16), nullable=False),
        sa.Column('token_hash', sa.String(length=128), nullable=False),
        sa.Column('scopes', sa.JSON(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True),
        sa.Column('last_used_at', sa.DateTime(), nullable=True),
        sa.Column('last_used_ip', sa.String(length=64), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['team_id'], ['team.id'], name='fk_api_token_team_id'),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_api_token_user_id'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_api_token_prefix', 'api_token', ['prefix'], unique=True)
    op.create_index('ix_api_token_user_id', 'api_token', ['user_id'], unique=False)

    with op.batch_alter_table('audit_log', schema=None) as batch_op:
        batch_op.add_column(sa.Column('actor_type', sa.String(length=16), nullable=True, server_default='user'))
        batch_op.add_column(sa.Column('token_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('result', sa.String(length=16), nullable=True, server_default='success'))
        batch_op.add_column(sa.Column('changes', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('request_id', sa.String(length=64), nullable=True))
        batch_op.alter_column('action', existing_type=sa.String(length=32), type_=sa.String(length=64),
                              existing_nullable=False)
    op.create_index('ix_audit_log_created_at', 'audit_log', ['created_at'], unique=False)
    op.create_index('ix_audit_log_user_id_created_at', 'audit_log', ['user_id', 'created_at'], unique=False)
    op.create_index('ix_audit_log_team_id_created_at', 'audit_log', ['team_id', 'created_at'], unique=False)
    op.create_index('ix_audit_log_resource', 'audit_log', ['resource_type', 'resource_id'], unique=False)

    with op.batch_alter_table('login_log', schema=None) as batch_op:
        batch_op.add_column(sa.Column('method', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('failure_code', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('token_id', sa.BigInteger(), nullable=True))
    op.create_index('ix_login_log_user_id_login_at', 'login_log', ['user_id', 'login_at'], unique=False)

    for table in ('spider', 'schedule'):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
            batch_op.create_foreign_key(f'fk_{table}_team_id', 'team', ['team_id'], ['id'])
        op.create_index(f'ix_{table}_team_id', table, ['team_id'], unique=False)

    # ------------------------------------------------------------------ 数据回填（幂等）
    bind = op.get_bind()
    _backfill_users(bind)
    _backfill_team_slugs(bind)
    _normalize_team_members(bind)
    _backfill_memberships(bind)
    _backfill_resource_teams(bind)
    _flag_default_admin_password(bind)

    # ------------------------------------------------------------------ 结构：回填后才能加的约束
    with op.batch_alter_table('team', schema=None) as batch_op:
        batch_op.alter_column('slug', existing_type=sa.String(length=64), nullable=False)
        batch_op.create_unique_constraint('uq_team_slug', ['slug'])

    with op.batch_alter_table('team_member', schema=None) as batch_op:
        batch_op.alter_column('role', existing_type=sa.String(length=32),
                              type_=sa.Enum(*TEAM_ROLES, name='teamrole'),
                              existing_nullable=True, nullable=False)
        batch_op.create_unique_constraint('uq_team_member_team_user', ['team_id', 'user_id'])


# ---------------------------------------------------------------------- 数据回填
def _q(bind, name: str) -> str:
    """按方言给标识符加引号（user 在 MySQL 是保留字）"""
    return bind.dialect.identifier_preparer.quote_identifier(name)


def _admin_user_ids(bind) -> set:
    """旧角色表里拥有 admin 角色的用户"""
    insp = sa.inspect(bind)
    if not (insp.has_table('role') and insp.has_table('user_role')):
        return set()
    rows = bind.execute(sa.text(
        "SELECT ur.user_id FROM user_role ur JOIN role r ON r.id = ur.role_id WHERE r.name = 'admin'"
    ))
    return {int(r[0]) for r in rows}


def _user_role_names(bind) -> dict:
    """{user_id: {旧角色名}}"""
    insp = sa.inspect(bind)
    if not (insp.has_table('role') and insp.has_table('user_role')):
        return {}
    result = {}
    rows = bind.execute(sa.text("SELECT ur.user_id, r.name FROM user_role ur JOIN role r ON r.id = ur.role_id"))
    for uid, name in rows:
        result.setdefault(int(uid), set()).add(name)
    return result


def _team_role_for(role_names: set) -> str:
    """旧全局角色 → 团队角色：admin → owner，user → developer，无角色 → viewer"""
    if 'admin' in role_names:
        return 'owner'
    if 'user' in role_names:
        return 'developer'
    return 'viewer'


def _backfill_users(bind):
    user = sa.table('user', sa.column('id'), sa.column('is_active'), sa.column('status'),
                    sa.column('is_superuser'))
    # status 只在仍为默认值时由 is_active 生成：重复执行不会覆盖之后人工改过的状态
    bind.execute(user.update().where(user.c.is_active == sa.false()).where(user.c.status == 'active')
                 .values(status='disabled'))
    bind.execute(user.update().where(user.c.is_active.is_(None)).values(is_active=sa.true()))
    admin_ids = _admin_user_ids(bind)
    if admin_ids:
        bind.execute(user.update().where(user.c.id.in_(admin_ids)).values(is_superuser=sa.true()))


def _slugify(name: str) -> str:
    slug = re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')
    return slug[:48]


def _backfill_team_slugs(bind):
    rows = bind.execute(sa.text("SELECT id, name, slug FROM team ORDER BY id")).fetchall()
    used = {r[2] for r in rows if r[2]}
    for tid, name, slug in rows:
        if slug:
            continue
        candidate = _slugify(name) or f'team-{tid}'
        if candidate in used:
            candidate = f'{candidate}-{tid}' if candidate != f'team-{tid}' else f'team-{tid}-{tid}'
        used.add(candidate)
        bind.execute(sa.text("UPDATE team SET slug = :s WHERE id = :i"), {'s': candidate, 'i': tid})


def _normalize_team_members(bind):
    """旧值 → 新枚举值；同一 (team_id, user_id) 只保留一行（角色取最高）"""
    roles_by_user = _user_role_names(bind)
    rows = bind.execute(sa.text("SELECT id, team_id, user_id, role FROM team_member ORDER BY id")).fetchall()
    keep = {}   # (team_id, user_id) -> (id, role)
    drop = []
    for mid, team_id, user_id, role in rows:
        if role in TEAM_ROLES:
            new_role = role
        elif role == 'admin':
            new_role = 'owner'
        else:
            new_role = _team_role_for(roles_by_user.get(int(user_id), set()))
        key = (int(team_id), int(user_id))
        if key in keep:
            kept_id, kept_role = keep[key]
            if _ROLE_RANK[new_role] > _ROLE_RANK[kept_role]:
                keep[key] = (kept_id, new_role)
            drop.append(mid)
        else:
            keep[key] = (mid, new_role)
    for mid in drop:
        bind.execute(sa.text("DELETE FROM team_member WHERE id = :i"), {'i': mid})
    for (_, _), (mid, new_role) in keep.items():
        bind.execute(sa.text("UPDATE team_member SET role = :r WHERE id = :i"), {'r': new_role, 'i': mid})


def _backfill_memberships(bind):
    """启用的用户加入团队。

    - 平台管理员：加入每个团队，角色 owner（保证每个团队至少有一个 owner；已有归属的提升为 owner）。
    - 其他用户：已有团队归属的保持原归属；没有任何归属的加入默认团队（最早创建的团队）。
      这与 P0 过渡规则下的可见范围一致——不会因为迁移让用户看到原先看不到的团队。
    - 角色按旧全局角色：admin → owner，user → developer，无角色 → viewer。
    """
    teams = [r[0] for r in bind.execute(sa.text("SELECT id FROM team ORDER BY created_at, id"))]
    if not teams:
        return
    default_team = teams[0]
    admin_ids = _admin_user_ids(bind)
    roles_by_user = _user_role_names(bind)
    existing = {}
    for team_id, user_id, role in bind.execute(sa.text("SELECT team_id, user_id, role FROM team_member")):
        existing[(int(team_id), int(user_id))] = role
    users = bind.execute(sa.text(f"SELECT id FROM {_q(bind, 'user')} WHERE status = 'active'")).fetchall()
    insert = sa.text("INSERT INTO team_member (user_id, team_id, role, joined_at) VALUES (:u, :t, :r, :j)")
    from datetime import datetime
    now = datetime.now()
    for (uid,) in users:
        uid = int(uid)
        if uid in admin_ids:
            for tid in teams:
                if (tid, uid) in existing:
                    if existing[(tid, uid)] != 'owner':
                        bind.execute(sa.text("UPDATE team_member SET role = 'owner' WHERE team_id = :t AND user_id = :u"),
                                     {'t': tid, 'u': uid})
                else:
                    bind.execute(insert, {'u': uid, 't': tid, 'r': 'owner', 'j': now})
            continue
        if any(k[1] == uid for k in existing):
            continue
        bind.execute(insert, {'u': uid, 't': default_team,
                              'r': _team_role_for(roles_by_user.get(uid, set())), 'j': now})


def _backfill_resource_teams(bind):
    for table in ('spider', 'schedule'):
        bind.execute(sa.text(
            f"UPDATE {table} SET team_id = (SELECT project.team_id FROM project WHERE project.id = {table}.project_id) "
            f"WHERE team_id IS NULL"
        ))


def _flag_default_admin_password(bind):
    """平台管理员（以及用户名为 admin 的账号）的密码若仍是 admin123，首次登录强制改密"""
    try:
        import bcrypt
    except ImportError:  # pragma: no cover
        return
    q = ("SELECT id, password_hash FROM {u} WHERE (is_superuser = :t OR username = 'admin') "
         "AND must_change_password = :f AND password_hash IS NOT NULL")
    q = q.format(u=_q(bind, 'user'))
    rows = bind.execute(sa.text(q), {'t': True, 'f': False}).fetchall()
    for uid, pw_hash in rows:
        try:
            weak = bcrypt.checkpw(b'admin123', pw_hash.encode('utf-8'))
        except ValueError:
            weak = False
        if weak:
            bind.execute(sa.text("UPDATE {u} SET must_change_password = :t WHERE id = :i".format(
                u=_q(bind, 'user'))), {'t': True, 'i': uid})


# ---------------------------------------------------------------------- downgrade
def _drop_fk_by_name_if_exists(batch_op, bind, table, name):
    names = {fk.get('name') for fk in sa.inspect(bind).get_foreign_keys(table)}
    if name in names:
        batch_op.drop_constraint(name, type_='foreignkey')


def _keep_fk_index(bind, table: str, column: str, dropping: str) -> None:
    """MySQL：外键列必须有以它开头的索引。upgrade 新建的复合索引会让 MySQL 静默删掉外键的隐式索引，
    downgrade 删除该复合索引前先补回一个同名于列的普通索引（与 MySQL 隐式索引同名），否则 errno 1553。"""
    if bind.dialect.name != 'mysql':
        return
    insp = sa.inspect(bind)
    candidates = [ix for ix in insp.get_indexes(table) if ix['name'] != dropping]
    candidates += [uq for uq in insp.get_unique_constraints(table) if uq['name'] != dropping]
    if any((ix.get('column_names') or [None])[0] == column for ix in candidates):
        return
    op.create_index(column, table, [column], unique=False)


def downgrade() -> None:
    bind = op.get_bind()

    _keep_fk_index(bind, 'team_member', 'team_id', 'uq_team_member_team_user')
    with op.batch_alter_table('team_member', schema=None) as batch_op:
        batch_op.drop_constraint('uq_team_member_team_user', type_='unique')
        batch_op.alter_column('role', existing_type=sa.Enum(*TEAM_ROLES, name='teamrole'),
                              type_=sa.String(length=32), existing_nullable=False, nullable=True)
        _drop_fk_by_name_if_exists(batch_op, bind, 'team_member', 'fk_team_member_invited_by')
        batch_op.drop_column('invited_by')

    with op.batch_alter_table('team', schema=None) as batch_op:
        batch_op.drop_constraint('uq_team_slug', type_='unique')
        _drop_fk_by_name_if_exists(batch_op, bind, 'team', 'fk_team_created_by')
        batch_op.drop_column('archived_at')
        batch_op.drop_column('created_by')
        batch_op.drop_column('slug')

    for table in ('schedule', 'spider'):
        # 先删外键再删其依赖的索引（MySQL errno 1553）
        with op.batch_alter_table(table, schema=None) as batch_op:
            _drop_fk_by_name_if_exists(batch_op, bind, table, f'fk_{table}_team_id')
        op.drop_index(f'ix_{table}_team_id', table_name=table)
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column('team_id')

    _keep_fk_index(bind, 'login_log', 'user_id', 'ix_login_log_user_id_login_at')
    op.drop_index('ix_login_log_user_id_login_at', table_name='login_log')
    with op.batch_alter_table('login_log', schema=None) as batch_op:
        batch_op.drop_column('token_id')
        batch_op.drop_column('failure_code')
        batch_op.drop_column('method')

    for name in ('ix_audit_log_resource', 'ix_audit_log_team_id_created_at',
                 'ix_audit_log_user_id_created_at', 'ix_audit_log_created_at'):
        for col in ('team_id', 'user_id'):
            if name.startswith(f'ix_audit_log_{col}_'):
                _keep_fk_index(bind, 'audit_log', col, name)
        op.drop_index(name, table_name='audit_log')
    with op.batch_alter_table('audit_log', schema=None) as batch_op:
        batch_op.alter_column('action', existing_type=sa.String(length=64), type_=sa.String(length=32),
                              existing_nullable=False)
        for col in ('request_id', 'changes', 'result', 'team_id', 'token_id', 'actor_type'):
            batch_op.drop_column(col)

    op.drop_table('api_token')

    # is_active 由 status 同步，downgrade 前再同步一次
    q = "UPDATE {u} SET is_active = CASE WHEN status = 'active' THEN 1 ELSE 0 END".format(u=_q(bind, 'user'))
    bind.execute(sa.text(q))
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.alter_column('password_hash', existing_type=sa.String(length=256), nullable=False)
        for col in ('external_id', 'auth_provider', 'locked_until', 'failed_login_count', 'last_login_at',
                    'password_changed_at', 'must_change_password', 'token_version', 'is_superuser', 'status'):
            batch_op.drop_column(col)

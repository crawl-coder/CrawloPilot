"""V3 P3: 运行参数分层、密钥表与 Git 凭据单表

Revision ID: p3_params
Revises: p3_code
Create Date: 2026-12-15

docs/v3-refactor-plan.md 4.2 / 6.2。

结构：
- 新表 secret（team_id、project_id 可空=团队级、name、value_enc、description、is_active、created_by、时间戳；
  唯一约束 (team_id, project_id, name)）。
- spider：+ default_args / default_settings / default_env（JSON）、timeout_seconds（Integer，可空）、
  retry_policy（JSON，P4 预留）；旧 config 保留只读。
- schedule：+ spider_args / settings / env（JSON）；retry_strategy 保持不动（只读兼容）。
- project：+ default_settings / default_env（JSON）。若另一组 p3_code 已加则跳过（SQLAlchemy inspector
  检查列是否存在后再 ALTER，避免差异冲突）。
- git_credential：+ scope（personal|team|platform，默认 platform）、owner_user_id、team_id、host。

数据回填（幂等，可重复调用 backfill 函数）：
1. spider.timeout_seconds ← config JSON 的 timeout_seconds / timeout（config 不修改）。
2. schedule.spider_args / settings / env ← retry_strategy JSON 中同名 key（retry_strategy 不修改）。
3. git_credential 存量行按引用爬虫 / 项目的 git_url 回填 host（无法确定的留空 = 仅管理员可用），scope 置 platform。
4. 爬虫行内联 Git 凭据：按（主机 + 用户名 + 密文）去重生成 git_credential 行并让爬虫 git_credential_id 指向它；
   同组爬虫都属于同一个团队时 scope=team（team_id=该团队），否则 scope=platform；无法解析主机的不迁移。
5. user.git_credentials 加密 JSON 解密后转为 scope=personal 行（owner_user_id=该用户、host 为空），
   成功后清空 user.git_credentials（列保留，下一版删除）。

两种方言（MySQL / SQLite）均可执行；downgrade 删除新增列与 secret 表（数据不保留）。
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

from alembic import op
import sqlalchemy as sa


revision = 'p3_params'
down_revision = 'p3_code'
branch_labels = None
depends_on = None


def _now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)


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


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def _ensure_columns(bind, table: str, columns):
    existing = _columns(bind, table)
    missing = [(name, factory) for name, factory in columns if name not in existing]
    if not missing:
        return
    with op.batch_alter_table(table, schema=None) as batch_op:
        for _name, factory in missing:
            batch_op.add_column(factory())


def upgrade() -> None:
    bind = op.get_bind()

    # 1) secret 表
    if 'secret' not in sa.inspect(bind).get_table_names():
        op.create_table(
            'secret',
            sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
            sa.Column('team_id', sa.BigInteger(), nullable=False),
            sa.Column('project_id', sa.BigInteger(), nullable=True),
            sa.Column('name', sa.String(length=128), nullable=False),
            sa.Column('value_enc', sa.Text(), nullable=False),
            sa.Column('description', sa.String(length=512), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['team_id'], ['team.id'], name='fk_secret_team_id'),
            sa.ForeignKeyConstraint(['project_id'], ['project.id'], name='fk_secret_project_id'),
            sa.ForeignKeyConstraint(['created_by'], ['user.id'], name='fk_secret_created_by'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('team_id', 'project_id', 'name', name='uq_secret_scope_name'),
        )

    # 2) project：条件补齐（另一组 p3_code 可能已加 default_settings / default_env）
    _ensure_columns(bind, 'project', [
        ('default_settings', lambda: sa.Column('default_settings', sa.JSON(), nullable=True)),
        ('default_env', lambda: sa.Column('default_env', sa.JSON(), nullable=True)),
    ])

    # 3) spider
    _ensure_columns(bind, 'spider', [
        ('default_args', lambda: sa.Column('default_args', sa.JSON(), nullable=True)),
        ('default_settings', lambda: sa.Column('default_settings', sa.JSON(), nullable=True)),
        ('default_env', lambda: sa.Column('default_env', sa.JSON(), nullable=True)),
        ('timeout_seconds', lambda: sa.Column('timeout_seconds', sa.Integer(), nullable=True)),
        ('retry_policy', lambda: sa.Column('retry_policy', sa.JSON(), nullable=True)),
    ])

    # 4) schedule
    _ensure_columns(bind, 'schedule', [
        ('spider_args', lambda: sa.Column('spider_args', sa.JSON(), nullable=True)),
        ('settings', lambda: sa.Column('settings', sa.JSON(), nullable=True)),
        ('env', lambda: sa.Column('env', sa.JSON(), nullable=True)),
    ])

    # 5) git_credential
    existing = _columns(bind, 'git_credential')
    with op.batch_alter_table('git_credential', schema=None) as batch_op:
        if 'scope' not in existing:
            batch_op.add_column(sa.Column('scope', sa.String(length=16), nullable=False,
                                          server_default='platform'))
        if 'owner_user_id' not in existing:
            batch_op.add_column(sa.Column('owner_user_id', sa.BigInteger(), nullable=True))
            batch_op.create_foreign_key('fk_git_credential_owner_user_id', 'user',
                                        ['owner_user_id'], ['id'])
        if 'team_id' not in existing:
            batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
            batch_op.create_foreign_key('fk_git_credential_team_id', 'team', ['team_id'], ['id'])
        if 'host' not in existing:
            batch_op.add_column(sa.Column('host', sa.String(length=256), nullable=True))

    backfill(bind)


def backfill(bind) -> dict:
    """数据回填（幂等）。返回统计，便于测试与报告。"""
    stats = {"spider_timeouts": 0, "schedules": 0, "credential_hosts": 0,
             "inline_credentials": 0, "spiders_linked": 0, "personal_credentials": 0}
    _backfill_spider_timeout(bind, stats)
    _backfill_schedule_params(bind, stats)
    _backfill_credential_hosts(bind, stats)
    _migrate_inline_credentials(bind, stats)
    _migrate_personal_credentials(bind, stats)
    return stats


# ==================== 各项回填 ====================

def _backfill_spider_timeout(bind, stats: dict) -> None:
    spider = sa.table('spider', sa.column('id', sa.BigInteger), sa.column('config', sa.JSON),
                      sa.column('timeout_seconds', sa.Integer()))
    rows = bind.execute(
        sa.select(spider.c.id, spider.c.config).where(spider.c.timeout_seconds.is_(None))).fetchall()
    for sid, raw_cfg in rows:
        cfg = _load_json(raw_cfg)
        if not isinstance(cfg, dict):
            continue
        value = cfg.get('timeout_seconds')
        if value is None:
            value = cfg.get('timeout')
        try:
            seconds = int(float(value))
        except (TypeError, ValueError):
            continue
        if seconds < 0:
            continue
        bind.execute(spider.update().where(spider.c.id == sid).values(timeout_seconds=seconds))
        stats["spider_timeouts"] += 1


def _backfill_schedule_params(bind, stats: dict) -> None:
    schedule = sa.table(
        'schedule',
        sa.column('id', sa.BigInteger),
        sa.column('retry_strategy', sa.JSON),
        sa.column('spider_args', sa.JSON),
        sa.column('settings', sa.JSON),
        sa.column('env', sa.JSON),
    )
    rows = bind.execute(sa.select(
        schedule.c.id, schedule.c.retry_strategy, schedule.c.spider_args,
        schedule.c.settings, schedule.c.env)).fetchall()
    for sid, raw_legacy, cur_args, cur_settings, cur_env in rows:
        legacy = _load_json(raw_legacy)
        if not isinstance(legacy, dict):
            continue
        values = {}
        for column, current, key in (('spider_args', cur_args, 'spider_args'),
                                     ('settings', cur_settings, 'settings'),
                                     ('env', cur_env, 'env')):
            if current is None and isinstance(legacy.get(key), dict):
                values[column] = legacy[key]
        if values:
            bind.execute(schedule.update().where(schedule.c.id == sid).values(**values))
            stats["schedules"] += 1


def _parse_host(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    from urllib.parse import urlparse
    url = str(url).strip()
    if not url:
        return None
    try:
        if '://' in url:
            host = urlparse(url).hostname
            return host.lower() if host else None
        import re
        m = re.match(r'^(?:[^@/\s]+@)?(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*):', url)
        if m:
            # 排除 user@host:path 时可能把 user@ 吃掉；scp 风格 host 在 @ 之后
            if '@' in url.split(':', 1)[0]:
                m = re.match(r'^[^@/\s]+@(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*):', url)
            if m:
                return m.group('host').lower()
    except ValueError:
        return None
    return None


def _backfill_credential_hosts(bind, stats: dict) -> None:
    cred = sa.table('git_credential', sa.column('id', sa.BigInteger), sa.column('scope', sa.String),
                    sa.column('host', sa.String))
    spider = sa.table('spider', sa.column('id', sa.BigInteger), sa.column('project_id', sa.BigInteger),
                      sa.column('git_url', sa.String), sa.column('git_credential_id', sa.BigInteger))
    project = sa.table('project', sa.column('id', sa.BigInteger), sa.column('git_url', sa.String))

    # 存量行的 scope 统一视作 platform
    bind.execute(cred.update().where(sa.or_(cred.c.scope.is_(None), cred.c.scope == '')).values(scope='platform'))

    rows = bind.execute(sa.select(cred.c.id, cred.c.host).where(cred.c.host.is_(None))).fetchall()
    for cid, _host in rows:
        host = None
        links = bind.execute(sa.select(spider.c.git_url, spider.c.project_id)
                             .where(spider.c.git_credential_id == cid)).fetchall()
        for git_url, project_id in links:
            host = _parse_host(git_url)
            if host:
                break
        if not host:
            for _u, project_id in links:
                if project_id is None:
                    continue
                purl = bind.execute(sa.select(project.c.git_url).where(project.c.id == project_id)).scalar()
                host = _parse_host(purl)
                if host:
                    break
        if host:
            bind.execute(cred.update().where(cred.c.id == cid).values(host=host))
            stats["credential_hosts"] += 1


def _migrate_inline_credentials(bind, stats: dict) -> None:
    from app.core.crypto import encrypt_if_plain

    spider = sa.table(
        'spider',
        sa.column('id', sa.BigInteger),
        sa.column('project_id', sa.BigInteger),
        sa.column('team_id', sa.BigInteger),
        sa.column('git_url', sa.String),
        sa.column('git_auth_type', sa.String),
        sa.column('git_username', sa.String),
        sa.column('git_password', sa.Text),
        sa.column('git_ssh_key', sa.Text),
        sa.column('git_passphrase', sa.Text),
        sa.column('git_credential_id', sa.BigInteger),
    )
    project = sa.table('project', sa.column('id', sa.BigInteger), sa.column('team_id', sa.BigInteger),
                       sa.column('git_url', sa.String))
    cred = sa.table(
        'git_credential',
        sa.column('id', sa.BigInteger), sa.column('name', sa.String), sa.column('description', sa.String),
        sa.column('auth_type', sa.String), sa.column('username', sa.String),
        sa.column('password', sa.Text), sa.column('ssh_key', sa.Text), sa.column('passphrase', sa.Text),
        sa.column('default_branch', sa.String), sa.column('scope', sa.String), sa.column('host', sa.String),
        sa.column('team_id', sa.BigInteger), sa.column('owner_user_id', sa.BigInteger),
        sa.column('is_active', sa.Boolean), sa.column('created_by', sa.BigInteger),
        sa.column('created_at', sa.DateTime), sa.column('updated_at', sa.DateTime),
    )

    rows = bind.execute(sa.select(
        spider.c.id, spider.c.project_id, spider.c.team_id, spider.c.git_url, spider.c.git_auth_type,
        spider.c.git_username, spider.c.git_password, spider.c.git_ssh_key, spider.c.git_passphrase,
    ).where(spider.c.git_credential_id.is_(None))).fetchall()

    groups: Dict[Tuple, dict] = {}
    project_cache: Dict[int, tuple] = {}
    for sid, project_id, team_id, git_url, auth_type, username, password, ssh_key, passphrase in rows:
        if not (password or ssh_key):
            continue
        proj = project_cache.get(project_id)
        if proj is None and project_id is not None:
            r = bind.execute(sa.select(project.c.team_id, project.c.git_url)
                             .where(project.c.id == project_id)).first()
            proj = (r[0], r[1]) if r else (None, None)
            project_cache[project_id] = proj
        proj_team, proj_url = proj or (None, None)
        host = _parse_host(git_url) or _parse_host(proj_url)
        if not host:
            continue  # 无法解析主机的不迁移
        effective_team = team_id if team_id is not None else proj_team
        key = (host, username or '', auth_type or 'password',
               password or '', ssh_key or '', passphrase or '')
        group = groups.setdefault(key, {"spiders": [], "teams": set(), "host": host,
                                        "username": username, "auth_type": auth_type or 'password',
                                        "password": password, "ssh_key": ssh_key,
                                        "passphrase": passphrase})
        group["spiders"].append(sid)
        if effective_team is not None:
            group["teams"].add(int(effective_team))

    now = _now()
    for key, group in groups.items():
        host = group["host"]
        teams = group["teams"]
        scope = 'team' if len(teams) == 1 else 'platform'
        team_id = next(iter(teams)) if scope == 'team' else None
        password_enc = encrypt_if_plain(group["password"]) if group["password"] else None
        ssh_key_enc = encrypt_if_plain(group["ssh_key"]) if group["ssh_key"] else None
        passphrase_enc = encrypt_if_plain(group["passphrase"]) if group["passphrase"] else None

        # 幂等：已存在同内容凭据则复用
        existing = bind.execute(sa.select(cred.c.id).where(
            cred.c.host == host,
            sa.func.coalesce(cred.c.username, '') == (group["username"] or ''),
            sa.func.coalesce(cred.c.password, '') == (password_enc or ''),
            sa.func.coalesce(cred.c.ssh_key, '') == (ssh_key_enc or ''),
            sa.func.coalesce(cred.c.passphrase, '') == (passphrase_enc or ''),
            sa.func.coalesce(cred.c.auth_type, 'password') == group["auth_type"],
        ).order_by(cred.c.id)).scalar()
        if existing is not None:
            cred_id = int(existing)
        else:
            digest = hashlib.sha256(repr(key).encode('utf-8')).hexdigest()[:8]
            base = f"inline-{host}-{group['username'] or 'user'}-{digest}"[:100]
            name = base
            suffix = 2
            while bind.execute(sa.select(cred.c.id).where(cred.c.name == name)).first() is not None:
                name = f"{base[:95]}-{suffix}"
                suffix += 1
            bind.execute(cred.insert().values(
                name=name, description='从爬虫内联凭据迁移', auth_type=group["auth_type"],
                username=group["username"] or None, password=password_enc, ssh_key=ssh_key_enc,
                passphrase=passphrase_enc, default_branch=None, scope=scope, host=host,
                team_id=team_id, owner_user_id=None, is_active=True, created_by=None,
                created_at=now, updated_at=now,
            ))
            cred_id = int(bind.execute(sa.select(cred.c.id).where(cred.c.name == name)).scalar())
            stats["inline_credentials"] += 1
        for sid in group["spiders"]:
            bind.execute(spider.update().where(spider.c.id == sid).values(git_credential_id=cred_id))
            stats["spiders_linked"] += 1


def _migrate_personal_credentials(bind, stats: dict) -> None:
    from app.core.crypto import decrypt_text, encrypt_if_plain

    user = sa.table('user', sa.column('id', sa.BigInteger), sa.column('username', sa.String),
                    sa.column('git_credentials', sa.Text))
    cred = sa.table(
        'git_credential',
        sa.column('id', sa.BigInteger), sa.column('name', sa.String), sa.column('description', sa.String),
        sa.column('auth_type', sa.String), sa.column('username', sa.String),
        sa.column('password', sa.Text), sa.column('ssh_key', sa.Text), sa.column('passphrase', sa.Text),
        sa.column('default_branch', sa.String), sa.column('scope', sa.String), sa.column('host', sa.String),
        sa.column('team_id', sa.BigInteger), sa.column('owner_user_id', sa.BigInteger),
        sa.column('is_active', sa.Boolean), sa.column('created_by', sa.BigInteger),
        sa.column('created_at', sa.DateTime), sa.column('updated_at', sa.DateTime),
    )
    now = _now()
    rows = bind.execute(sa.select(user.c.id, user.c.username, user.c.git_credentials)
                        .where(user.c.git_credentials.isnot(None))).fetchall()
    for uid, username, blob in rows:
        if not blob:
            bind.execute(user.update().where(user.c.id == uid).values(git_credentials=None))
            continue
        plain = decrypt_text(blob)
        if plain is None and isinstance(blob, str) and blob.strip().startswith('{'):
            plain = blob
        if not plain:
            continue
        try:
            data = json.loads(plain)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        existing = bind.execute(sa.select(cred.c.id).where(
            cred.c.scope == 'personal', cred.c.owner_user_id == uid)).first()
        if existing is None:
            base = f"personal:{username or uid}"[:100]
            name = base
            suffix = 2
            while bind.execute(sa.select(cred.c.id).where(cred.c.name == name)).first() is not None:
                name = f"{base[:95]}-{suffix}"
                suffix += 1
            bind.execute(cred.insert().values(
                name=name, description='个人 Git 凭据', auth_type=data.get('auth_type') or 'password',
                username=data.get('username') or None,
                password=encrypt_if_plain(data.get('password')) if data.get('password') else None,
                ssh_key=encrypt_if_plain(data.get('ssh_key')) if data.get('ssh_key') else None,
                passphrase=encrypt_if_plain(data.get('passphrase')) if data.get('passphrase') else None,
                default_branch=data.get('default_branch') or None, scope='personal', host=None,
                team_id=None, owner_user_id=uid, is_active=True, created_by=uid,
                created_at=now, updated_at=now,
            ))
            stats["personal_credentials"] += 1
        # 转换完成（或该用户已有 personal 行）后清空旧列
        bind.execute(user.update().where(user.c.id == uid).values(git_credentials=None))


# ==================== downgrade ====================

def downgrade() -> None:
    bind = op.get_bind()

    if 'secret' in sa.inspect(bind).get_table_names():
        op.drop_table('secret')

    existing = _columns(bind, 'git_credential')
    if existing:
        with op.batch_alter_table('git_credential', schema=None) as batch_op:
            if 'owner_user_id' in existing:
                batch_op.drop_constraint('fk_git_credential_owner_user_id', type_='foreignkey')
                batch_op.drop_column('owner_user_id')
            if 'team_id' in existing:
                batch_op.drop_constraint('fk_git_credential_team_id', type_='foreignkey')
                batch_op.drop_column('team_id')
            if 'host' in existing:
                batch_op.drop_column('host')
            if 'scope' in existing:
                batch_op.drop_column('scope')

    existing = _columns(bind, 'spider')
    drop = [name for name in ('retry_policy', 'timeout_seconds', 'default_env', 'default_settings',
                              'default_args') if name in existing]
    if drop:
        with op.batch_alter_table('spider', schema=None) as batch_op:
            for name in drop:
                batch_op.drop_column(name)

    existing = _columns(bind, 'schedule')
    drop = [name for name in ('env', 'settings', 'spider_args') if name in existing]
    if drop:
        with op.batch_alter_table('schedule', schema=None) as batch_op:
            for name in drop:
                batch_op.drop_column(name)

    # project.default_settings / default_env 归 p3_code 管理，downgrade 到 p3_code 时保留

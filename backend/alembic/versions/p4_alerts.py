"""V3 P4: 告警引擎重做（规则作用域与参数、渠道加密配置、记录状态与指纹、通知发送队列）

Revision ID: p4_alerts
Revises: p4_schedule
Create Date: 2026-12-15

docs/v3-refactor-plan.md 4.3 / 5.6 / 6.3 / 7 节 P4。

结构：
- alert_rule：rule_type 由枚举改为 String(32)（新规则类型见 app.models.AlertRuleType）；
  + team_id（可空，外键 team）、scope_type（team/project/spider/server_label）、scope_ref(JSON)、
  config(JSON)、silent_until(DateTime)、notify_on_resolve(Boolean)。
- alert_rule_channel：规则与渠道多对多（唯一键 rule_id + channel_id）。
- alert_record：+ team_id、status(firing/resolved)、fingerprint、occurrence_count、first_seen_at、
  last_seen_at、resolved_at、resolved_by、rule_snapshot(JSON)；索引 (fingerprint,status)、
  (team_id,created_at)、(status)。
- alert_channel：channel_type 由枚举改为 String(16)（dingtalk/feishu/wecom/email/webhook）；
  + team_id（空 = 平台级）、config(JSON，敏感字段 Fernet 加密）；webhook_url 保留可空兼容列。
- alert_outbox：通知发送队列（record_id、channel_id、payload、status、attempts、last_error、
  next_attempt_at、created_at、sent_at），失败指数退避重试。
- alert_cursor：周期扫描游标（schedule_fire 消费位置）。

数据回填（幂等，可重复调用 backfill 函数）：
1. alert_rule.rule_type 旧值映射：TASK_FAILED→run_failed、TASK_TIMEOUT→run_timeout、
   ZOMBIE_CONVERGED→run_lost、SUCCESS_RATE→error_rate，其余转小写保留；
   scope_type 由 spider_id / project_id 推导；scope_ref 填 spider_id / project_id；
   team_id 由 spider → project 推导，无法推导时归最早创建的团队（默认团队）。
2. alert_record：status 置 firing、occurrence_count=1、first_seen_at/last_seen_at=created_at、
   event_type 旧规则类型同样映射；fingerprint 按"规则 + 对象"生成；team_id 取自规则；
   rule_snapshot 由规则名/级别/阈值生成。
3. alert_channel：channel_type WECHAT→wecom、CUSTOM→webhook，其余转小写；旧 webhook_url
   加密迁入 config（dingtalk/feishu/wecom 用 webhook_url 键，webhook 用 url 键）；webhook_url 列保留。

方言：MySQL 与 SQLite 均可执行（ALTER 走 batch_alter_table）。
downgrade：结构回滚（新表删除、新增列删除、类型改回旧枚举），数据/配置不反向转换。
"""
import json
from datetime import datetime
from typing import Dict, Optional

from alembic import op
import sqlalchemy as sa


revision = 'p4_alerts'
down_revision = 'p4_schedule'
branch_labels = None
depends_on = None

OLD_RULE_TYPES = ('TASK_FAILED', 'TASK_TIMEOUT', 'CONSECUTIVE_FAILURES', 'SUCCESS_RATE',
                  'NODE_OFFLINE', 'ZOMBIE_CONVERGED')
NEW_RULE_TYPES = ('run_failed', 'run_timeout', 'run_lost', 'consecutive_failures', 'zero_items',
                  'items_drop', 'error_rate', 'duration_anomaly', 'stale_spider', 'schedule_missed',
                  'node_offline', 'queue_backlog', 'dead_letter', 'runtime_alert')
OLD_CHANNEL_TYPES = ('DINGTALK', 'WECHAT', 'FEISHU', 'CUSTOM')
NEW_CHANNEL_TYPES = ('dingtalk', 'feishu', 'wecom', 'email', 'webhook')

RULE_TYPE_ALIASES = {
    'TASK_FAILED': 'run_failed', 'task_failed': 'run_failed',
    'TASK_TIMEOUT': 'run_timeout', 'task_timeout': 'run_timeout',
    'ZOMBIE_CONVERGED': 'run_lost', 'zombie_converged': 'run_lost',
    'SUCCESS_RATE': 'error_rate', 'success_rate': 'error_rate',
    'CONSECUTIVE_FAILURES': 'consecutive_failures',
    'NODE_OFFLINE': 'node_offline',
}
CHANNEL_TYPE_ALIASES = {
    'DINGTALK': 'dingtalk', 'WECHAT': 'wecom', 'wechat': 'wecom', 'FEISHU': 'feishu',
    'CUSTOM': 'webhook', 'custom': 'webhook',
}


def _now():
    from app.core.time_utils import cn_now
    return cn_now()


def _columns(bind, table: str):
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c['name'] for c in insp.get_columns(table)}


def _to_datetime(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return _now()
    return value if value is not None else _now()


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


def _normalize_rule_type(value) -> str:
    if value is None:
        return 'run_failed'
    v = str(value)
    if v in RULE_TYPE_ALIASES:
        return RULE_TYPE_ALIASES[v]
    low = v.lower()
    if low in RULE_TYPE_ALIASES:
        return RULE_TYPE_ALIASES[low]
    return low


def _normalize_channel_type(value) -> str:
    v = str(value or '')
    if v in CHANNEL_TYPE_ALIASES:
        return CHANNEL_TYPE_ALIASES[v]
    low = v.lower()
    if low in CHANNEL_TYPE_ALIASES:
        return CHANNEL_TYPE_ALIASES[low]
    if low in NEW_CHANNEL_TYPES:
        return low
    return 'webhook'


def upgrade() -> None:
    bind = op.get_bind()

    # 1) alert_rule 加列 + rule_type 改字符串
    with op.batch_alter_table('alert_rule', schema=None) as batch_op:
        batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('scope_type', sa.String(length=16), server_default='team', nullable=False))
        batch_op.add_column(sa.Column('scope_ref', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('config', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('silent_until', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('notify_on_resolve', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.alter_column('rule_type', existing_type=sa.Enum(*OLD_RULE_TYPES, name='alertruletype'),
                              type_=sa.String(length=32), existing_nullable=False)
        batch_op.create_foreign_key('fk_alert_rule_team_id', 'team', ['team_id'], ['id'])

    # 2) alert_record 加列
    with op.batch_alter_table('alert_record', schema=None) as batch_op:
        batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('status', sa.String(length=16), server_default='firing', nullable=False))
        batch_op.add_column(sa.Column('fingerprint', sa.String(length=128), server_default='', nullable=False))
        batch_op.add_column(sa.Column('occurrence_count', sa.Integer(), server_default='1', nullable=False))
        batch_op.add_column(sa.Column('first_seen_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('last_seen_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('resolved_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('resolved_by', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('rule_snapshot', sa.JSON(), nullable=True))
    op.create_index('ix_alert_record_fingerprint_status', 'alert_record', ['fingerprint', 'status'], unique=False)
    op.create_index('ix_alert_record_team_created', 'alert_record', ['team_id', 'created_at'], unique=False)
    op.create_index('ix_alert_record_status', 'alert_record', ['status'], unique=False)

    # 3) alert_channel 加列 + channel_type 改字符串 + webhook_url 可空
    with op.batch_alter_table('alert_channel', schema=None) as batch_op:
        batch_op.add_column(sa.Column('team_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('config', sa.JSON(), nullable=True))
        batch_op.alter_column('channel_type',
                              existing_type=sa.Enum(*OLD_CHANNEL_TYPES, name='alertchanneltype'),
                              type_=sa.String(length=16), existing_nullable=False)
        batch_op.alter_column('webhook_url', existing_type=sa.String(length=512), nullable=True)
        batch_op.create_foreign_key('fk_alert_channel_team_id', 'team', ['team_id'], ['id'])

    # 4) 新表
    op.create_table(
        'alert_rule_channel',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('rule_id', sa.BigInteger(), nullable=False),
        sa.Column('channel_id', sa.BigInteger(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['rule_id'], ['alert_rule.id'],
                                name='fk_alert_rule_channel_rule_id', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['channel_id'], ['alert_channel.id'],
                                name='fk_alert_rule_channel_channel_id', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('rule_id', 'channel_id', name='uq_alert_rule_channel'),
    )
    op.create_table(
        'alert_outbox',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('record_id', sa.BigInteger(), nullable=False),
        sa.Column('channel_id', sa.BigInteger(), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=True),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('next_attempt_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['record_id'], ['alert_record.id'],
                                name='fk_alert_outbox_record_id', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['channel_id'], ['alert_channel.id'],
                                name='fk_alert_outbox_channel_id', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_alert_outbox_status_next', 'alert_outbox', ['status', 'next_attempt_at'], unique=False)
    op.create_table(
        'alert_cursor',
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('last_id', sa.BigInteger(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('name'),
    )

    backfill(bind)


# ==================== 数据回填 ====================

def backfill(bind) -> dict:
    """数据回填（幂等）。返回统计，便于测试与报告。"""
    stats = {"rules": 0, "records": 0, "channels": 0}
    rules = _backfill_rules(bind, stats)
    _backfill_records(bind, stats, rules)
    _backfill_channels(bind, stats)
    return stats


def _default_team_id(bind) -> Optional[int]:
    if 'team' not in sa.inspect(bind).get_table_names():
        return None
    row = bind.execute(sa.text("SELECT id FROM team ORDER BY id LIMIT 1")).first()
    return int(row[0]) if row else None


def _derive_rule_team(bind, spider_id, project_id, default_team) -> Optional[int]:
    if spider_id is not None:
        row = bind.execute(sa.text(
            "SELECT s.team_id, p.team_id FROM spider s LEFT JOIN project p ON p.id = s.project_id "
            "WHERE s.id = :sid"), {'sid': spider_id}).first()
        if row:
            if row[0] is not None:
                return int(row[0])
            if row[1] is not None:
                return int(row[1])
    if project_id is not None:
        row = bind.execute(sa.text("SELECT team_id FROM project WHERE id = :pid"),
                           {'pid': project_id}).first()
        if row and row[0] is not None:
            return int(row[0])
    return default_team


def _backfill_rules(bind, stats: dict) -> Dict[int, dict]:
    default_team = _default_team_id(bind)
    rule = sa.table(
        'alert_rule',
        sa.column('id', sa.BigInteger), sa.column('name', sa.String), sa.column('rule_type', sa.String),
        sa.column('team_id', sa.BigInteger), sa.column('spider_id', sa.BigInteger),
        sa.column('project_id', sa.BigInteger), sa.column('scope_type', sa.String),
        sa.column('scope_ref', sa.JSON), sa.column('scope_ref_text', sa.String),
        sa.column('severity', sa.String), sa.column('threshold', sa.Integer),
        sa.column('window_minutes', sa.Integer), sa.column('config', sa.JSON),
        sa.column('created_at', sa.DateTime),
    )
    # 只选择真实列（scope_ref 在 SQLite 中是 JSON 文本，按 JSON 类型读取）
    row_sql = ("SELECT id, name, rule_type, team_id, spider_id, project_id, scope_type, scope_ref, "
               "severity, threshold, window_minutes, config, created_at FROM alert_rule ORDER BY id")
    rows = bind.execute(sa.text(row_sql)).fetchall()
    result: Dict[int, dict] = {}
    for (rid, name, rtype, team_id, spider_id, project_id, scope_type, raw_ref,
         severity, threshold, window_minutes, raw_config, created_at) in rows:
        values = {}
        new_type = _normalize_rule_type(rtype)
        if str(rtype) != new_type:
            values['rule_type'] = new_type
        ref = _load_json(raw_ref)
        cfg = _load_json(raw_config)
        if str(rtype) in ('SUCCESS_RATE', 'success_rate') and not isinstance(cfg, dict) and threshold is not None:
            try:
                old_th = int(threshold)
                values['config'] = {'threshold_percent': max(0, 100 - old_th)}
                cfg = values['config']
            except (TypeError, ValueError):
                pass

        new_scope = scope_type or ''
        if new_scope not in ('team', 'project', 'spider', 'server_label'):
            new_scope = ''
        # 存量行 scope_type 是列默认值 team（scope_ref 为空）：按 spider_id / project_id 回填推导
        if new_scope in ('', 'team') and not isinstance(ref, dict):
            if spider_id is not None:
                new_scope = 'spider'
            elif project_id is not None:
                new_scope = 'project'
            elif not new_scope:
                new_scope = 'team'
        if new_scope != scope_type:
            values['scope_type'] = new_scope

        if not isinstance(ref, dict):
            if new_scope == 'spider' and spider_id is not None:
                ref = {'spider_id': int(spider_id)}
                values['scope_ref'] = ref
            elif new_scope == 'project' and project_id is not None:
                ref = {'project_id': int(project_id)}
                values['scope_ref'] = ref
            elif new_scope in ('team', 'server_label'):
                ref = ref if isinstance(ref, dict) else None
        elif new_scope == 'spider' and ref.get('spider_id') is None and spider_id is not None:
            ref = {**ref, 'spider_id': int(spider_id)}
            values['scope_ref'] = ref
        elif new_scope == 'project' and ref.get('project_id') is None and project_id is not None:
            ref = {**ref, 'project_id': int(project_id)}
            values['scope_ref'] = ref

        new_team = team_id
        if new_team is None:
            new_team = _derive_rule_team(bind, spider_id, project_id, default_team)
            if new_team is not None:
                values['team_id'] = int(new_team)

        if values:
            bind.execute(rule.update().where(rule.c.id == rid).values(**values))
            stats['rules'] += 1
        result[int(rid)] = {
            'name': name, 'rule_type': new_type, 'team_id': int(new_team) if new_team is not None else None,
            'severity': str(severity) if severity is not None else None,
            'threshold': threshold, 'window_minutes': window_minutes,
            'config': _load_json(raw_config),
            'spider_id': spider_id, 'project_id': project_id,
            'scope_type': new_scope,
        }
    return result


def _record_object_key(bind, rule_info: dict, target_id, target_name, record_id) -> str:
    rtype = rule_info['rule_type']
    if target_id is None:
        key = target_name or record_id
        return f"target:{key}"
    tid = int(target_id)
    if rtype == 'node_offline':
        return f"server:{tid}"
    if rtype == 'schedule_missed':
        return f"schedule:{tid}"
    if rtype == 'stale_spider':
        return f"spider:{tid}"
    if rtype in ('run_failed', 'run_timeout', 'run_lost', 'consecutive_failures', 'zero_items',
                 'items_drop', 'error_rate', 'duration_anomaly', 'queue_backlog', 'dead_letter'):
        row = bind.execute(sa.text("SELECT spider_id FROM task_instance WHERE id = :tid"),
                           {'tid': tid}).first()
        if row and row[0] is not None:
            return f"spider:{int(row[0])}"
        return f"run:{tid}"
    return f"run:{tid}"


def _backfill_records(bind, stats: dict, rules: Dict[int, dict]) -> None:
    rec = sa.table(
        'alert_record',
        sa.column('id', sa.BigInteger), sa.column('rule_id', sa.BigInteger),
        sa.column('event_type', sa.String), sa.column('target_id', sa.BigInteger),
        sa.column('target_name', sa.String), sa.column('team_id', sa.BigInteger),
        sa.column('status', sa.String), sa.column('fingerprint', sa.String),
        sa.column('occurrence_count', sa.Integer), sa.column('first_seen_at', sa.DateTime),
        sa.column('last_seen_at', sa.DateTime), sa.column('rule_snapshot', sa.JSON),
        sa.column('created_at', sa.DateTime),
    )
    rows = bind.execute(sa.text(
        "SELECT id, rule_id, event_type, target_id, target_name, team_id, status, fingerprint, "
        "occurrence_count, first_seen_at, last_seen_at, rule_snapshot, created_at "
        "FROM alert_record ORDER BY id")).fetchall()
    for (rec_id, rule_id, event_type, target_id, target_name, team_id, status, fingerprint,
         occ, first_seen, last_seen, snapshot, created_at) in rows:
        info = rules.get(int(rule_id)) if rule_id is not None else None
        values = {}
        new_event = _normalize_rule_type(event_type) if event_type else None
        if new_event and new_event != event_type:
            values['event_type'] = new_event[:32]
        if status not in ('firing', 'resolved'):
            values['status'] = 'firing'
        if occ is None or int(occ) < 1:
            values['occurrence_count'] = 1
        if first_seen is None:
            values['first_seen_at'] = _to_datetime(created_at)
        if last_seen is None:
            values['last_seen_at'] = _to_datetime(created_at) if created_at is not None else _to_datetime(first_seen)
        if team_id is None and info and info.get('team_id') is not None:
            values['team_id'] = info['team_id']
        if not fingerprint:
            info_for_fp = info or {'rule_type': new_event or 'run_failed'}
            obj = _record_object_key(bind, info_for_fp, target_id, target_name, rec_id)
            values['fingerprint'] = f"{int(rule_id)}:{obj}"[:128]
        if snapshot is None and info:
            values['rule_snapshot'] = {
                'name': info.get('name'), 'rule_type': info.get('rule_type'),
                'severity': info.get('severity'), 'threshold': info.get('threshold'),
                'window_minutes': info.get('window_minutes'), 'config': info.get('config'),
            }
        if values:
            bind.execute(rec.update().where(rec.c.id == rec_id).values(**values))
            stats['records'] += 1


def _backfill_channels(bind, stats: dict) -> None:
    from app.core.crypto import encrypt_if_plain

    ch = sa.table(
        'alert_channel',
        sa.column('id', sa.BigInteger), sa.column('channel_type', sa.String),
        sa.column('webhook_url', sa.String), sa.column('config', sa.JSON),
        sa.column('team_id', sa.BigInteger),
    )
    rows = bind.execute(sa.text(
        "SELECT id, channel_type, webhook_url, config, team_id FROM alert_channel ORDER BY id")).fetchall()
    for cid, ctype, webhook_url, raw_config, team_id in rows:
        values = {}
        new_type = _normalize_channel_type(ctype)
        if str(ctype) != new_type:
            values['channel_type'] = new_type
        cfg = _load_json(raw_config)
        if not isinstance(cfg, dict):
            cfg = None
        if cfg is None and webhook_url:
            url_enc = encrypt_if_plain(str(webhook_url))
            if new_type == 'webhook':
                cfg = {'url': url_enc}
            elif new_type in ('dingtalk', 'feishu', 'wecom'):
                cfg = {'webhook_url': url_enc}
            values['config'] = cfg
        if values:
            bind.execute(ch.update().where(ch.c.id == cid).values(**values))
            stats['channels'] += 1


# ==================== 回滚 ====================

def downgrade() -> None:
    bind = op.get_bind()

    # 类型值转回旧枚举名，避免旧枚举约束拒绝新值
    bind.execute(sa.text(
        "UPDATE alert_rule SET rule_type = CASE "
        "WHEN rule_type IN ('run_failed','task_failed') THEN 'TASK_FAILED' "
        "WHEN rule_type IN ('run_timeout','task_timeout') THEN 'TASK_TIMEOUT' "
        "WHEN rule_type = 'consecutive_failures' THEN 'CONSECUTIVE_FAILURES' "
        "WHEN rule_type IN ('error_rate','success_rate') THEN 'SUCCESS_RATE' "
        "WHEN rule_type = 'node_offline' THEN 'NODE_OFFLINE' "
        "WHEN rule_type IN ('run_lost','zombie_converged') THEN 'ZOMBIE_CONVERGED' "
        "ELSE 'TASK_FAILED' END"))
    bind.execute(sa.text(
        "UPDATE alert_channel SET channel_type = CASE "
        "WHEN channel_type = 'dingtalk' THEN 'DINGTALK' "
        "WHEN channel_type = 'feishu' THEN 'FEISHU' "
        "WHEN channel_type IN ('wecom','wechat') THEN 'WECHAT' "
        "ELSE 'CUSTOM' END"))
    bind.execute(sa.text("UPDATE alert_channel SET webhook_url = '' WHERE webhook_url IS NULL"))

    op.drop_index('ix_alert_outbox_status_next', table_name='alert_outbox')
    op.drop_table('alert_cursor')
    op.drop_table('alert_outbox')
    op.drop_table('alert_rule_channel')

    op.drop_index('ix_alert_record_status', table_name='alert_record')
    op.drop_index('ix_alert_record_team_created', table_name='alert_record')
    op.drop_index('ix_alert_record_fingerprint_status', table_name='alert_record')
    with op.batch_alter_table('alert_record', schema=None) as batch_op:
        batch_op.drop_column('rule_snapshot')
        batch_op.drop_column('resolved_by')
        batch_op.drop_column('resolved_at')
        batch_op.drop_column('last_seen_at')
        batch_op.drop_column('first_seen_at')
        batch_op.drop_column('occurrence_count')
        batch_op.drop_column('fingerprint')
        batch_op.drop_column('status')
        batch_op.drop_column('team_id')

    with op.batch_alter_table('alert_channel', schema=None) as batch_op:
        batch_op.drop_constraint('fk_alert_channel_team_id', type_='foreignkey')
        batch_op.alter_column('webhook_url', existing_type=sa.String(length=512), nullable=False)
        batch_op.alter_column('channel_type', existing_type=sa.String(length=16),
                              type_=sa.Enum(*OLD_CHANNEL_TYPES, name='alertchanneltype'),
                              existing_nullable=False)
        batch_op.drop_column('config')
        batch_op.drop_column('team_id')

    with op.batch_alter_table('alert_rule', schema=None) as batch_op:
        batch_op.drop_constraint('fk_alert_rule_team_id', type_='foreignkey')
        batch_op.alter_column('rule_type', existing_type=sa.String(length=32),
                              type_=sa.Enum(*OLD_RULE_TYPES, name='alertruletype'),
                              existing_nullable=False)
        batch_op.drop_column('notify_on_resolve')
        batch_op.drop_column('silent_until')
        batch_op.drop_column('config')
        batch_op.drop_column('scope_ref')
        batch_op.drop_column('scope_type')
        batch_op.drop_column('team_id')

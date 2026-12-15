"""迁移 p4_alerts 的回填：规则作用域/团队/类型映射、记录状态与指纹、渠道配置加密迁移、幂等与降级。"""
import importlib.util
import json
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p4", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)

_p4_spec = importlib.util.spec_from_file_location(
    "p4_alerts_migration", BACKEND_DIR / "alembic" / "versions" / "p4_alerts.py")
p4_alerts = importlib.util.module_from_spec(_p4_spec)
sys.modules[_p4_spec.name] = p4_alerts
_p4_spec.loader.exec_module(p4_alerts)


def _upgrade(engine, rev="head"):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _downgrade(engine, rev):
    with engine.begin() as conn:
        command.downgrade(migrate.alembic_config(conn), rev)


def _js(value):
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    return json.loads(value) if isinstance(value, str) else value


def _make_legacy_db(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p4.sqlite'}")
    _upgrade(engine, "p3_params")
    now = "2026-01-01 00:00:00"
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 'A', 'a', :n)", n=now)
        x("INSERT INTO team (id, name, slug, created_at) VALUES (2, 'B', 'b', :n)", n=now)
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'p1', 1)")
        x("INSERT INTO spider (id, name, project_id, team_id) VALUES (1, 's1', 1, 1)")
        x("INSERT INTO task_instance (id, spider_id, status, created_at) VALUES (10, 1, 'FAILED', :n)", n=now)

        # 旧规则：类型存储为旧枚举名（或小写），无 team / scope / config
        rules = [
            (1, "失败规则", "TASK_FAILED", 1, None, 1, 60, 30, "WARNING"),
            (2, "成功率", "SUCCESS_RATE", None, 1, 80, 60, 30, "WARNING"),
            (3, "离线", "NODE_OFFLINE", None, None, 1, 60, 30, "CRITICAL"),
            (4, "连败", "consecutive_failures", None, None, 2, 60, 30, "WARNING"),
        ]
        for rid, name, rtype, sid, pid, th, win, cd, sev in rules:
            x("INSERT INTO alert_rule (id, name, rule_type, spider_id, project_id, threshold, "
              "window_minutes, cooldown_minutes, severity, enabled, created_at, updated_at) "
              "VALUES (:i, :n, :t, :s, :p, :th, :w, :c, :sev, 1, :now, :now)",
              i=rid, n=name, t=rtype, s=sid, p=pid, th=th, w=win, c=cd, sev=sev, now=now)

        x("INSERT INTO alert_record (id, rule_id, event_type, target_id, target_name, message, "
          "severity, acknowledged, created_at) VALUES "
          "(1, 1, 'task_failed', 10, 's1', 'failed', 'WARNING', 0, :n)", n=now)
        x("INSERT INTO alert_record (id, rule_id, event_type, target_id, target_name, message, "
          "severity, acknowledged, created_at) VALUES "
          "(2, 3, 'node_offline', 20, 'srv', 'offline', 'CRITICAL', 0, :n)", n=now)

        x("INSERT INTO alert_channel (id, name, channel_type, webhook_url, enabled, created_at) "
          "VALUES (1, 'dd', 'DINGTALK', 'https://oapi.dingtalk.com/robot/send?access_token=abc', 1, :n)", n=now)
        x("INSERT INTO alert_channel (id, name, channel_type, webhook_url, enabled, created_at) "
          "VALUES (2, 'custom', 'CUSTOM', 'https://hook.example.com/in', 1, :n)", n=now)
        x("INSERT INTO alert_channel (id, name, channel_type, webhook_url, enabled, created_at) "
          "VALUES (3, 'wx', 'WECHAT', 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k', 1, :n)", n=now)
    return engine


def test_p4_alerts_backfill_and_idempotent(tmp_path):
    from app.core.crypto import decrypt_text

    engine = _make_legacy_db(tmp_path)
    _upgrade(engine)
    insp = sa.inspect(engine)
    assert {"alert_rule_channel", "alert_outbox", "alert_cursor"} <= set(insp.get_table_names())
    assert {"team_id", "scope_type", "scope_ref", "config", "silent_until", "notify_on_resolve"} <= \
           {c["name"] for c in insp.get_columns("alert_rule")}
    assert {"status", "fingerprint", "occurrence_count", "first_seen_at", "last_seen_at",
            "resolved_at", "resolved_by", "rule_snapshot", "team_id"} <= \
           {c["name"] for c in insp.get_columns("alert_record")}
    assert {"team_id", "config"} <= {c["name"] for c in insp.get_columns("alert_channel")}

    rule_t = sa.Table("alert_rule", sa.MetaData(), autoload_with=engine)
    rec_t = sa.Table("alert_record", sa.MetaData(), autoload_with=engine)
    ch_t = sa.Table("alert_channel", sa.MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        rules = {r.id: r for r in conn.execute(sa.select(rule_t).order_by(rule_t.c.id))}
        recs = {r.id: r for r in conn.execute(sa.select(rec_t).order_by(rec_t.c.id))}
        chans = {c.id: c for c in conn.execute(sa.select(ch_t).order_by(ch_t.c.id))}

    # 规则作用域 / 团队 / 类型映射 / 参数兼容
    assert rules[1].rule_type == "run_failed" and rules[1].team_id == 1
    assert rules[1].scope_type == "spider" and _js(rules[1].scope_ref) == {"spider_id": 1}
    assert rules[1].spider_id == 1
    assert rules[2].rule_type == "error_rate" and rules[2].team_id == 1
    assert rules[2].scope_type == "project" and _js(rules[2].scope_ref) == {"project_id": 1}
    assert _js(rules[2].config) == {"threshold_percent": 20}
    assert rules[3].rule_type == "node_offline" and rules[3].team_id == 1
    assert rules[3].scope_type == "team"
    assert rules[4].rule_type == "consecutive_failures" and rules[4].team_id == 1
    assert rules[4].scope_type == "team"
    assert rules[4].notify_on_resolve is False

    # 记录状态 / 指纹 / 时间 / 团队 / 快照
    r1, r2 = recs[1], recs[2]
    assert r1.status == "firing" and r1.occurrence_count == 1
    assert r1.event_type == "run_failed" and r1.team_id == 1
    assert r1.fingerprint == "1:spider:1"
    assert r1.first_seen_at is not None and r1.last_seen_at is not None
    assert _js(r1.rule_snapshot)["name"] == "失败规则"
    assert r2.event_type == "node_offline" and r2.fingerprint == "3:server:20" and r2.team_id == 1
    assert r2.status == "firing" and r2.first_seen_at is not None

    # 渠道类型映射 + config 加密迁移（webhook_url 列保留）
    c1, c2, c3 = chans[1], chans[2], chans[3]
    assert c1.channel_type == "dingtalk" and c1.team_id is None
    cfg1 = _js(c1.config)
    assert cfg1["webhook_url"].startswith("gAAAA")
    assert decrypt_text(cfg1["webhook_url"]) == "https://oapi.dingtalk.com/robot/send?access_token=abc"
    assert c1.webhook_url.endswith("access_token=abc")
    assert c2.channel_type == "webhook" and _js(c2.config)["url"].startswith("gAAAA")
    assert decrypt_text(_js(c2.config)["url"]) == "https://hook.example.com/in"
    assert c3.channel_type == "wecom" and decrypt_text(_js(c3.config)["webhook_url"]).endswith("key=k")

    # 幂等：再次执行 backfill 不新增 / 不改写
    with engine.begin() as conn:
        stats = p4_alerts.backfill(conn)
    assert stats == {"rules": 0, "records": 0, "channels": 0}
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(rule_t)).scalar() == 4
        assert conn.execute(sa.select(sa.func.count()).select_from(rec_t)).scalar() == 2
        assert conn.execute(sa.select(sa.func.count()).select_from(ch_t)).scalar() == 3

    # downgrade → 结构回滚；再 upgrade 可重复执行
    _downgrade(engine, "p3_params")
    insp = sa.inspect(engine)
    assert "alert_outbox" not in insp.get_table_names()
    assert "alert_rule_channel" not in insp.get_table_names()
    assert "team_id" not in {c["name"] for c in insp.get_columns("alert_rule")}
    assert "config" not in {c["name"] for c in insp.get_columns("alert_channel")}
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT rule_type FROM alert_rule WHERE id=1")).scalar() == "TASK_FAILED"
        assert conn.execute(sa.text("SELECT channel_type FROM alert_channel WHERE id=1")).scalar() == "DINGTALK"
    _upgrade(engine)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT rule_type FROM alert_rule WHERE id=1")).scalar() == "run_failed"
        cfg_back = _js(conn.execute(sa.text("SELECT config FROM alert_channel WHERE id=1")).scalar())
        assert decrypt_text(cfg_back["webhook_url"]).endswith("access_token=abc")
    engine.dispose()

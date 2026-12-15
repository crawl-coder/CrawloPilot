"""
告警 API（V3 P4 重做，docs/v3-refactor-plan.md 5.6 / 6.3）

- 规则：列表（分页 {total, items}，按团队 / 作用域 / 类型筛选）、创建、更新、删除、
  静默（minutes 或 until）、解除静默；返回绑定渠道。权限 alert:read / alert:write（团队级），
  平台级规则与平台级渠道需要 platform:alerts。
- 渠道：GET/POST /alerts/channels、PATCH（兼容 PUT）/DELETE /alerts/channels/{id}、
  POST /alerts/channels/{id}/test；配置中的 webhook / 加签 secret / SMTP 密码只写不读，返回脱敏值。
- 记录：列表（分页与筛选）、确认 /ack（兼容 /acknowledge）、批量确认、手动解决 /resolve。
- 告警评估与通知发送在 scheduler / all 进程循环中执行，本 API 只入队 alert_outbox，不阻塞请求。
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.access import ensure_team_permission, get_project_for_user, get_spider_for_user
from app.core.audit import audit_action
from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.pagination import clamp_pagination
from app.core.permissions import Perm, Principal, authorize, mark_denied, requires
from app.core.time_utils import cn_now
from app.models import (
    AlertChannel, AlertOutbox, AlertRecord, AlertRule, AlertRuleChannel,
    AlertScopeType, AlertSeverity,
)
from app.services import notification_service
from app.services.alert_engine import (
    UNAVAILABLE_RULE_TYPES, VALID_RULE_TYPES, normalize_rule_type, resolve_record,
)

router = APIRouter(prefix="/alerts", tags=["告警"])

VALID_SCOPES = {s.value for s in AlertScopeType}
TZ_CN = ZoneInfo("Asia/Shanghai")


# ==================== Schemas ====================

class AlertRuleCreate(BaseModel):
    name: str
    rule_type: str
    team_id: Optional[int] = None
    scope_type: Optional[str] = None
    scope_ref: Optional[Dict[str, Any]] = None
    spider_id: Optional[int] = None
    project_id: Optional[int] = None
    threshold: Optional[int] = None
    window_minutes: Optional[int] = 60
    cooldown_minutes: Optional[int] = 30
    config: Optional[Dict[str, Any]] = None
    severity: str = "warning"
    enabled: bool = True
    notify_on_resolve: bool = False
    channel_ids: Optional[List[int]] = None


class AlertRuleUpdate(BaseModel):
    name: Optional[str] = None
    rule_type: Optional[str] = None
    team_id: Optional[int] = None
    scope_type: Optional[str] = None
    scope_ref: Optional[Dict[str, Any]] = None
    spider_id: Optional[int] = None
    project_id: Optional[int] = None
    threshold: Optional[int] = None
    window_minutes: Optional[int] = None
    cooldown_minutes: Optional[int] = None
    config: Optional[Dict[str, Any]] = None
    severity: Optional[str] = None
    enabled: Optional[bool] = None
    notify_on_resolve: Optional[bool] = None
    channel_ids: Optional[List[int]] = None


class SilencePayload(BaseModel):
    minutes: Optional[int] = None
    until: Optional[datetime] = None


class AlertChannelCreate(BaseModel):
    name: str
    channel_type: str
    team_id: Optional[int] = None
    config: Optional[Dict[str, Any]] = None
    webhook_url: Optional[str] = None  # 兼容旧客户端：按渠道类型写入 config 并加密
    enabled: bool = True


class AlertChannelUpdate(BaseModel):
    name: Optional[str] = None
    channel_type: Optional[str] = None
    team_id: Optional[int] = None
    config: Optional[Dict[str, Any]] = None
    webhook_url: Optional[str] = None
    enabled: Optional[bool] = None


class BatchAckPayload(BaseModel):
    ids: Optional[List[int]] = None
    record_ids: Optional[List[int]] = None


class ResolvePayload(BaseModel):
    note: Optional[str] = None


# ==================== 通用辅助 ====================

def _serialize_rule(db: Session, rule: AlertRule, now: Optional[datetime] = None) -> dict:
    now = now or cn_now()
    links = (
        db.query(AlertChannel)
        .join(AlertRuleChannel, AlertRuleChannel.channel_id == AlertChannel.id)
        .filter(AlertRuleChannel.rule_id == rule.id)
        .order_by(AlertChannel.id)
        .all()
    )
    silent_until = rule.silent_until
    silenced = bool(silent_until and silent_until > now)
    remaining = int((silent_until - now).total_seconds()) if silenced else 0
    sev = rule.severity.value if hasattr(rule.severity, "value") else (rule.severity or "warning")
    rt_value = str(rule.rule_type.value if hasattr(rule.rule_type, "value") else rule.rule_type)
    return {
        # 暂不可用的规则类型（dead_letter / runtime_alert）：保留但不会触发，前端标注"暂不可用"
        "available": rt_value not in UNAVAILABLE_RULE_TYPES,
        "unavailable_reason": UNAVAILABLE_RULE_TYPES.get(rt_value),
        "id": rule.id,
        "name": rule.name,
        "rule_type": str(rule.rule_type.value if hasattr(rule.rule_type, "value") else rule.rule_type),
        "team_id": rule.team_id,
        "scope_type": rule.scope_type or "team",
        "scope_ref": rule.scope_ref or {},
        "spider_id": rule.spider_id,
        "project_id": rule.project_id,
        "threshold": rule.threshold,
        "window_minutes": rule.window_minutes,
        "cooldown_minutes": rule.cooldown_minutes,
        "config": rule.config or {},
        "severity": sev,
        "enabled": bool(rule.enabled),
        "silent_until": silent_until,
        "is_silenced": silenced,
        "silent_remaining_seconds": remaining,
        "notify_on_resolve": bool(rule.notify_on_resolve),
        "created_by": rule.created_by,
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
        "channel_ids": [ch.id for ch in links],
        "channels": [
            {"id": ch.id, "name": ch.name, "channel_type": ch.channel_type, "enabled": bool(ch.enabled)}
            for ch in links
        ],
    }


def _serialize_record(db: Session, rec: AlertRecord) -> dict:
    rule_name = None
    if isinstance(rec.rule_snapshot, dict):
        rule_name = rec.rule_snapshot.get("name")
    if not rule_name and rec.rule_id:
        rule = db.query(AlertRule).filter(AlertRule.id == rec.rule_id).first()
        if rule is not None:
            rule_name = rule.name
    sev = rec.severity.value if hasattr(rec.severity, "value") else (rec.severity or "warning")
    return {
        "id": rec.id,
        "rule_id": rec.rule_id,
        "rule_name": rule_name,
        "event_type": rec.event_type,
        "status": rec.status or "firing",
        "fingerprint": rec.fingerprint,
        "target_id": rec.target_id,
        "target_name": rec.target_name,
        "team_id": rec.team_id,
        "message": rec.message,
        "severity": sev,
        "acknowledged": bool(rec.acknowledged),
        "acknowledged_by": rec.acknowledged_by,
        "acknowledged_at": rec.acknowledged_at,
        "occurrence_count": rec.occurrence_count or 1,
        "first_seen_at": rec.first_seen_at or rec.created_at,
        "last_seen_at": rec.last_seen_at or rec.created_at,
        "resolved_at": rec.resolved_at,
        "resolved_by": rec.resolved_by,
        "rule_snapshot": rec.rule_snapshot,
        "created_at": rec.created_at,
    }


def _serialize_channel(ch: AlertChannel) -> dict:
    masked, flags = notification_service.mask_channel_config(ch)
    ch_type = notification_service.normalize_channel_type(ch.channel_type)
    url = None
    if ch_type != "email":
        url = masked.get("url") or masked.get("webhook_url")
    return {
        "id": ch.id,
        "name": ch.name,
        "channel_type": ch_type,
        "team_id": ch.team_id,
        "enabled": bool(ch.enabled),
        "config": masked,
        "has_secret": flags.get("has_secret", False),
        "has_password": flags.get("has_password", False),
        "webhook_url": url,
        "created_at": ch.created_at,
    }


def _deny_not_found(p: Principal, perm: str, team_id, resource, detail: str):
    if team_id is not None:
        mark_denied(p, perm, team_id, resource)
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


# ==================== 规则权限与作用域 ====================

def _get_rule_for_user(db: Session, p: Principal, rule_id: int, perm: str = Perm.ALERT_READ) -> AlertRule:
    rule = db.query(AlertRule).filter(AlertRule.id == rule_id).first()
    if rule is None:
        raise HTTPException(status_code=404, detail="规则不存在")
    if rule.team_id is None:
        if not p.has(Perm.PLATFORM_ALERTS):
            _deny_not_found(p, perm, None, ("alert_rule", rule.id), "规则不存在")
        if perm != Perm.ALERT_READ:
            authorize(p, Perm.PLATFORM_ALERTS, resource=("alert_rule", rule.id))
        return rule
    if not p.has(Perm.ALERT_READ, rule.team_id):
        _deny_not_found(p, perm, rule.team_id, ("alert_rule", rule.id), "规则不存在")
    if perm != Perm.ALERT_READ:
        authorize(p, perm, rule.team_id, resource=("alert_rule", rule.id))
    p.audit_state["team_id"] = rule.team_id
    return rule


def _default_rule_config(rule_type: str, threshold: Optional[int]) -> Dict[str, Any]:
    return {}


def _prepare_config(rule_type: str, config: Optional[Dict[str, Any]], threshold: Optional[int]) -> Dict[str, Any]:
    cfg = dict(config or {})
    if rule_type == "zero_items":
        cfg.setdefault("threshold", threshold if threshold is not None else 0)
    elif rule_type == "consecutive_failures":
        cfg.setdefault("count", threshold if threshold is not None else 3)
    elif rule_type == "items_drop":
        cfg.setdefault("window", 5)
        cfg.setdefault("percent", 50)
        cfg.setdefault("min_samples", 1)
    elif rule_type == "error_rate":
        cfg.setdefault("threshold_percent", threshold if threshold is not None else 10)
    elif rule_type == "duration_anomaly":
        cfg.setdefault("multiplier", 3)
        cfg.setdefault("window", 10)
        cfg.setdefault("min_samples", 3)
    elif rule_type == "stale_spider":
        cfg.setdefault("hours", 24)
    elif rule_type == "node_offline":
        cfg.setdefault("minutes", 0)
    elif rule_type == "queue_backlog":
        cfg.setdefault("threshold", threshold if threshold is not None else 100)
    elif rule_type == "dead_letter":
        cfg.setdefault("threshold", threshold if threshold is not None else 0)
    return cfg


def _default_threshold(rule_type: str) -> int:
    return {"zero_items": 0, "consecutive_failures": 3, "error_rate": 10, "node_offline": 0,
            "queue_backlog": 100, "dead_letter": 0}.get(rule_type, 1)


def _validate_scope_fields(db: Session, p: Principal, *, scope_type: Optional[str], scope_ref: Optional[Dict],
                           spider_id: Optional[int], project_id: Optional[int], team_id: Optional[int],
                           perm: str = Perm.ALERT_WRITE):
    """结合作用域校验权限并返回 (scope_type, scope_ref, team_id, spider_id, project_id)。"""
    ref = dict(scope_ref or {})
    st = (scope_type or "").strip().lower()
    if not st:
        if spider_id is not None or ref.get("spider_id") is not None:
            st = "spider"
        elif project_id is not None or ref.get("project_id") is not None:
            st = "project"
        else:
            st = "team"
    if st not in VALID_SCOPES:
        raise HTTPException(status_code=400, detail=f"不支持的作用域类型: {st}，可选: {', '.join(sorted(VALID_SCOPES))}")

    if st == "spider":
        sid = ref.get("spider_id") if ref.get("spider_id") is not None else spider_id
        try:
            sid = int(sid)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="spider 作用域必须提供 scope_ref.spider_id 或 spider_id")
        spider = get_spider_for_user(db, p, sid, perm)
        project = spider.project
        derived_team = project.team_id if project is not None else None
        if derived_team is None:
            raise HTTPException(status_code=400, detail="爬虫所属项目缺少团队")
        if team_id is not None and int(team_id) != int(derived_team):
            raise HTTPException(status_code=400, detail="team_id 与爬虫所属团队不一致")
        return st, {"spider_id": sid}, int(derived_team), sid, project.id if project is not None else None

    if st == "project":
        pid = ref.get("project_id") if ref.get("project_id") is not None else project_id
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="project 作用域必须提供 scope_ref.project_id 或 project_id")
        project = get_project_for_user(db, p, pid, perm)
        if team_id is not None and int(team_id) != int(project.team_id):
            raise HTTPException(status_code=400, detail="team_id 与项目所属团队不一致")
        return st, {"project_id": pid}, int(project.team_id), None, pid

    if st == "team":
        tid = team_id if team_id is not None else ref.get("team_id")
        if tid is None:
            # 平台级规则（team_id 为空）：匹配所有团队的该类型事件，仅管理员可创建
            if not p.has(Perm.PLATFORM_ALERTS):
                authorize(p, Perm.PLATFORM_ALERTS)
            return st, (ref if ref else None), None, None, None
        try:
            tid = int(tid)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="无效的 team_id")
        ensure_team_permission(db, p, tid, perm)
        return st, (ref if ref else None), tid, None, None

    # server_label：平台级（team_id 为空，需要 platform:alerts）或团队级
    if not ref:
        raise HTTPException(status_code=400, detail="server_label 作用域必须提供 scope_ref 标签键值")
    normalized = {}
    for k, v in ref.items():
        key = str(k).strip()
        if not key or v is None or str(v).strip() == "":
            raise HTTPException(status_code=400, detail="server_label 的标签键值不能为空")
        normalized[key] = v
    if team_id is None:
        if not p.has(Perm.PLATFORM_ALERTS):
            authorize(p, Perm.PLATFORM_ALERTS)
        return st, normalized, None, None, None
    ensure_team_permission(db, p, int(team_id), perm)
    return st, normalized, int(team_id), None, None


def _apply_channel_links(db: Session, p: Principal, rule: AlertRule, channel_ids: List[int]):
    ids = []
    for cid in channel_ids or []:
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="无效的渠道 ID")
        if cid not in ids:
            ids.append(cid)
    channels = []
    for cid in ids:
        ch = db.query(AlertChannel).filter(AlertChannel.id == cid).first()
        if ch is None:
            raise HTTPException(status_code=404, detail=f"通知渠道不存在: {cid}")
        if ch.team_id is None:
            if not p.has(Perm.PLATFORM_ALERTS):
                _deny_not_found(p, Perm.ALERT_WRITE, None, ("alert_channel", ch.id), f"通知渠道不存在: {cid}")
        else:
            if not p.has(Perm.ALERT_READ, ch.team_id):
                _deny_not_found(p, Perm.ALERT_WRITE, ch.team_id, ("alert_channel", ch.id), f"通知渠道不存在: {cid}")
            if rule.team_id is not None and int(ch.team_id) != int(rule.team_id):
                raise HTTPException(status_code=400, detail=f"渠道 {ch.name} 不属于规则所在团队")
            if rule.team_id is None:
                raise HTTPException(status_code=400, detail=f"渠道 {ch.name} 不是平台级渠道")
        channels.append(ch)
    db.query(AlertRuleChannel).filter(AlertRuleChannel.rule_id == rule.id).delete(synchronize_session=False)
    for ch in channels:
        db.add(AlertRuleChannel(rule_id=rule.id, channel_id=ch.id, created_at=cn_now()))


# ==================== 规则接口 ====================

@router.get("/rules")
@requires(Perm.ALERT_READ)
async def list_rules(
    team_id: Optional[int] = None,
    scope_type: Optional[str] = None,
    rule_type: Optional[str] = None,
    enabled: Optional[bool] = None,
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    authorize(principal, Perm.ALERT_READ)
    skip, limit = clamp_pagination(skip, limit, default_limit=50)
    q = db.query(AlertRule)
    if team_id is not None:
        if not principal.has(Perm.ALERT_READ, team_id):
            raise HTTPException(status_code=404, detail="团队不存在")
        q = q.filter(AlertRule.team_id == team_id)
    else:
        team_ids = principal.team_ids_with(Perm.ALERT_READ)
        if team_ids is not None:
            if not team_ids:
                return {"total": 0, "items": []}
            q = q.filter(AlertRule.team_id.in_(team_ids))
    if scope_type:
        st = scope_type.strip().lower()
        if st not in VALID_SCOPES:
            raise HTTPException(status_code=400, detail=f"不支持的作用域类型: {scope_type}")
        q = q.filter(AlertRule.scope_type == st)
    if rule_type:
        rt = normalize_rule_type(rule_type)
        if rt is None:
            raise HTTPException(status_code=400, detail=f"不支持的规则类型: {rule_type}")
        q = q.filter(AlertRule.rule_type == rt)
    if enabled is not None:
        q = q.filter(AlertRule.enabled == enabled)
    total = q.count()
    rows = q.order_by(AlertRule.created_at.desc(), AlertRule.id.desc()).offset(skip).limit(limit).all()
    now = cn_now()
    return {"total": total, "items": [_serialize_rule(db, r, now) for r in rows]}


@router.post("/rules", status_code=201)
@audit_action("alert.rule.create", "alert_rule")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def create_rule(
    data: AlertRuleCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rt = normalize_rule_type(data.rule_type)
    if rt is None:
        raise HTTPException(status_code=400,
                            detail=f"不支持的规则类型: {data.rule_type}，可选: "
                                   f"{', '.join(sorted(VALID_RULE_TYPES - set(UNAVAILABLE_RULE_TYPES)))}")
    if rt in UNAVAILABLE_RULE_TYPES:
        raise HTTPException(status_code=400, detail=f"规则类型 {rt} {UNAVAILABLE_RULE_TYPES[rt]}")
    try:
        severity = AlertSeverity(data.severity)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"不支持的严重级别: {data.severity}")
    if not (data.name or "").strip():
        raise HTTPException(status_code=400, detail="规则名称不能为空")
    if data.config is not None and not isinstance(data.config, dict):
        raise HTTPException(status_code=400, detail="config 必须是对象")
    if data.cooldown_minutes is not None and data.cooldown_minutes < 0:
        raise HTTPException(status_code=400, detail="cooldown_minutes 不能为负数")
    if data.window_minutes is not None and data.window_minutes < 0:
        raise HTTPException(status_code=400, detail="window_minutes 不能为负数")

    st, ref, team_id, spider_id, project_id = _validate_scope_fields(
        db, principal, scope_type=data.scope_type, scope_ref=data.scope_ref,
        spider_id=data.spider_id, project_id=data.project_id, team_id=data.team_id)
    if team_id is not None:
        principal.audit_state["team_id"] = team_id
    threshold = data.threshold if data.threshold is not None else _default_threshold(rt)
    cfg = _prepare_config(rt, data.config, threshold)
    if rt in ("zero_items", "queue_backlog", "dead_letter") and data.threshold is None:
        threshold = int(cfg.get("threshold", threshold))

    rule = AlertRule(
        name=data.name.strip(), rule_type=rt, team_id=team_id,
        scope_type=st, scope_ref=ref, spider_id=spider_id, project_id=project_id,
        threshold=threshold, window_minutes=data.window_minutes,
        cooldown_minutes=data.cooldown_minutes, config=cfg,
        severity=severity, enabled=bool(data.enabled),
        notify_on_resolve=bool(data.notify_on_resolve),
        created_by=principal.user.id,
    )
    db.add(rule)
    db.flush()
    if data.channel_ids is not None:
        _apply_channel_links(db, principal, rule, data.channel_ids)
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule)


@router.put("/rules/{rule_id}")
@router.patch("/rules/{rule_id}")
@audit_action("alert.rule.update", "alert_rule")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def update_rule(
    rule_id: int,
    data: AlertRuleUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rule = _get_rule_for_user(db, principal, rule_id, Perm.ALERT_WRITE)
    payload = data.model_dump(exclude_unset=True)
    if "name" in payload and payload["name"] is not None:
        if not str(payload["name"]).strip():
            raise HTTPException(status_code=400, detail="规则名称不能为空")
        rule.name = str(payload["name"]).strip()
    if "rule_type" in payload and payload["rule_type"] is not None:
        rt = normalize_rule_type(payload["rule_type"])
        if rt is None:
            raise HTTPException(status_code=400, detail=f"不支持的规则类型: {payload['rule_type']}")
        current = str(rule.rule_type.value if hasattr(rule.rule_type, "value") else rule.rule_type)
        if rt in UNAVAILABLE_RULE_TYPES and rt != current:
            raise HTTPException(status_code=400, detail=f"规则类型 {rt} {UNAVAILABLE_RULE_TYPES[rt]}")
        rule.rule_type = rt
    if "severity" in payload and payload["severity"] is not None:
        try:
            rule.severity = AlertSeverity(payload["severity"])
        except ValueError:
            raise HTTPException(status_code=400, detail=f"不支持的严重级别: {payload['severity']}")
    if "threshold" in payload and payload["threshold"] is not None:
        rule.threshold = int(payload["threshold"])
    if "window_minutes" in payload and payload["window_minutes"] is not None:
        rule.window_minutes = int(payload["window_minutes"])
    if "cooldown_minutes" in payload and payload["cooldown_minutes"] is not None:
        if int(payload["cooldown_minutes"]) < 0:
            raise HTTPException(status_code=400, detail="cooldown_minutes 不能为负数")
        rule.cooldown_minutes = int(payload["cooldown_minutes"])
    if "enabled" in payload and payload["enabled"] is not None:
        rule.enabled = bool(payload["enabled"])
    if "notify_on_resolve" in payload and payload["notify_on_resolve"] is not None:
        rule.notify_on_resolve = bool(payload["notify_on_resolve"])
    if "config" in payload and payload["config"] is not None:
        if not isinstance(payload["config"], dict):
            raise HTTPException(status_code=400, detail="config 必须是对象")
        merged = {**(rule.config if isinstance(rule.config, dict) else {}), **payload["config"]}
        rule.config = _prepare_config(str(rule.rule_type), merged, rule.threshold)
    elif "rule_type" in payload and payload["rule_type"] is not None:
        rule.config = _prepare_config(str(rule.rule_type), rule.config if isinstance(rule.config, dict) else {},
                                      rule.threshold)

    scope_keys = {"scope_type", "scope_ref", "spider_id", "project_id", "team_id"}
    if scope_keys & set(payload.keys()):
        new_scope_type = payload.get("scope_type", rule.scope_type)
        new_scope_ref = payload.get("scope_ref", rule.scope_ref)
        new_spider_id = payload.get("spider_id", rule.spider_id)
        new_project_id = payload.get("project_id", rule.project_id)
        new_team_id = payload.get("team_id", rule.team_id)
        # 显式传 null 的兼容字段：若同时切换作用域类型，清空不相关字段
        if "scope_type" in payload and payload["scope_type"] is not None:
            if payload["scope_type"] != rule.scope_type:
                if "spider_id" not in payload:
                    new_spider_id = None
                if "project_id" not in payload:
                    new_project_id = None
                if "scope_ref" not in payload:
                    new_scope_ref = None
        st, ref, team_id, spider_id, project_id = _validate_scope_fields(
            db, principal, scope_type=new_scope_type, scope_ref=new_scope_ref,
            spider_id=new_spider_id, project_id=new_project_id, team_id=new_team_id)
        rule.scope_type = st
        rule.scope_ref = ref
        rule.team_id = team_id
        rule.spider_id = spider_id
        rule.project_id = project_id
        if team_id is not None:
            principal.audit_state["team_id"] = team_id

    if "channel_ids" in payload and payload["channel_ids"] is not None:
        _apply_channel_links(db, principal, rule, payload["channel_ids"])
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule)


@router.delete("/rules/{rule_id}")
@audit_action("alert.rule.delete", "alert_rule")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def delete_rule(
    rule_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rule = _get_rule_for_user(db, principal, rule_id, Perm.ALERT_WRITE)
    # 显式删除关联，兼容 SQLite（默认不检查外键）
    record_ids = [r[0] for r in db.query(AlertRecord.id).filter(AlertRecord.rule_id == rule.id).all()]
    if record_ids:
        db.query(AlertOutbox).filter(AlertOutbox.record_id.in_(record_ids)).delete(synchronize_session=False)
        db.query(AlertRecord).filter(AlertRecord.rule_id == rule.id).delete(synchronize_session=False)
    db.query(AlertRuleChannel).filter(AlertRuleChannel.rule_id == rule.id).delete(synchronize_session=False)
    db.delete(rule)
    db.commit()
    return {"message": "规则已删除"}


@router.post("/rules/{rule_id}/silence")
@audit_action("alert.rule.silence", "alert_rule")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def silence_rule(
    rule_id: int,
    data: SilencePayload,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rule = _get_rule_for_user(db, principal, rule_id, Perm.ALERT_WRITE)
    now = cn_now()
    if data.minutes is None and data.until is None:
        raise HTTPException(status_code=400, detail="必须提供 minutes 或 until")
    if data.minutes is not None:
        if data.minutes <= 0:
            raise HTTPException(status_code=400, detail="minutes 必须大于 0")
        until = now + timedelta(minutes=int(data.minutes))
    else:
        until = data.until
        if until.tzinfo is not None:
            until = until.astimezone(TZ_CN).replace(tzinfo=None)
        if until <= now:
            raise HTTPException(status_code=400, detail="静默截止时间必须晚于当前时间")
    rule.silent_until = until
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule, now)


@router.post("/rules/{rule_id}/unsilence")
@router.delete("/rules/{rule_id}/silence")
@audit_action("alert.rule.unsilence", "alert_rule")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def unsilence_rule(
    rule_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rule = _get_rule_for_user(db, principal, rule_id, Perm.ALERT_WRITE)
    rule.silent_until = None
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule)


# ==================== 渠道接口 ====================

def _get_channel_for_user(db: Session, p: Principal, channel_id: int, perm: str = Perm.ALERT_READ) -> AlertChannel:
    ch = db.query(AlertChannel).filter(AlertChannel.id == channel_id).first()
    if ch is None:
        raise HTTPException(status_code=404, detail="通道不存在")
    if ch.team_id is None:
        if not p.has(Perm.PLATFORM_ALERTS):
            _deny_not_found(p, perm, None, ("alert_channel", ch.id), "通道不存在")
        if perm != Perm.ALERT_READ:
            authorize(p, Perm.PLATFORM_ALERTS, resource=("alert_channel", ch.id))
        return ch
    if not p.has(Perm.ALERT_READ, ch.team_id):
        _deny_not_found(p, perm, ch.team_id, ("alert_channel", ch.id), "通道不存在")
    if perm != Perm.ALERT_READ:
        authorize(p, perm, ch.team_id, resource=("alert_channel", ch.id))
    p.audit_state["team_id"] = ch.team_id
    return ch


def _incoming_channel_config(channel_type: str, config: Optional[Dict[str, Any]],
                             webhook_url: Optional[str]) -> Dict[str, Any]:
    incoming = dict(config or {})
    if webhook_url:
        if channel_type == "webhook":
            incoming.setdefault("url", webhook_url)
        elif channel_type in ("dingtalk", "feishu", "wecom"):
            incoming.setdefault("webhook_url", webhook_url)
    return incoming


@router.get("/channels")
@requires(Perm.ALERT_READ)
async def list_channels(
    team_id: Optional[int] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    authorize(principal, Perm.ALERT_READ)
    q = db.query(AlertChannel)
    if team_id is not None:
        if not principal.has(Perm.ALERT_READ, team_id):
            raise HTTPException(status_code=404, detail="团队不存在")
        q = q.filter(AlertChannel.team_id == team_id)
    else:
        team_ids = principal.team_ids_with(Perm.ALERT_READ)
        if team_ids is not None:
            if not team_ids:
                return []
            q = q.filter(AlertChannel.team_id.in_(team_ids))
    return [_serialize_channel(ch) for ch in q.order_by(AlertChannel.created_at.desc(), AlertChannel.id.desc()).all()]


@router.post("/channels", status_code=201)
@audit_action("alert.channel.create", "alert_channel")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def create_channel(
    data: AlertChannelCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    try:
        ch_type = notification_service.normalize_channel_type(data.channel_type)
    except notification_service.ChannelConfigError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not (data.name or "").strip():
        raise HTTPException(status_code=400, detail="渠道名称不能为空")
    team_id = data.team_id
    if team_id is None:
        if not principal.has(Perm.PLATFORM_ALERTS):
            authorize(principal, Perm.PLATFORM_ALERTS)
    else:
        try:
            team_id = int(team_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="无效的 team_id")
        ensure_team_permission(db, principal, team_id, Perm.ALERT_WRITE)
        principal.audit_state["team_id"] = team_id
    incoming = _incoming_channel_config(ch_type, data.config, data.webhook_url)
    try:
        packed = notification_service.pack_channel_config(ch_type, incoming, None)
    except notification_service.ChannelConfigError as e:
        raise HTTPException(status_code=400, detail=str(e))
    ch = AlertChannel(
        name=data.name.strip(), channel_type=ch_type, team_id=team_id,
        config=packed, webhook_url=None, enabled=bool(data.enabled),
    )
    db.add(ch)
    db.commit()
    db.refresh(ch)
    return _serialize_channel(ch)


@router.patch("/channels/{channel_id}")
@router.put("/channels/{channel_id}")
@audit_action("alert.channel.update", "alert_channel")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def update_channel(
    channel_id: int,
    data: AlertChannelUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    ch = _get_channel_for_user(db, principal, channel_id, Perm.ALERT_WRITE)
    payload = data.model_dump(exclude_unset=True)
    old_type = notification_service.normalize_channel_type(ch.channel_type)
    new_type = old_type
    if payload.get("channel_type") is not None:
        try:
            new_type = notification_service.normalize_channel_type(payload["channel_type"])
        except notification_service.ChannelConfigError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if "team_id" in payload:
        new_team = payload["team_id"]
        if new_team != ch.team_id:
            if new_team is None:
                if not principal.has(Perm.PLATFORM_ALERTS):
                    authorize(principal, Perm.PLATFORM_ALERTS)
            else:
                ensure_team_permission(db, principal, int(new_team), Perm.ALERT_WRITE)
                principal.audit_state["team_id"] = int(new_team)
            ch.team_id = int(new_team) if new_team is not None else None
    if "name" in payload and payload["name"] is not None:
        if not str(payload["name"]).strip():
            raise HTTPException(status_code=400, detail="渠道名称不能为空")
        ch.name = str(payload["name"]).strip()
    if "enabled" in payload and payload["enabled"] is not None:
        ch.enabled = bool(payload["enabled"])

    config_touched = ("config" in payload and payload["config"] is not None) or \
                     ("webhook_url" in payload and payload["webhook_url"]) or new_type != old_type
    if new_type != old_type or ("config" in payload and payload["config"] is not None) or \
            ("webhook_url" in payload and payload["webhook_url"]):
        incoming = _incoming_channel_config(new_type, payload.get("config"), payload.get("webhook_url"))
        existing_plain = notification_service.decrypt_channel_config(ch) if new_type == old_type else None
        try:
            ch.config = notification_service.pack_channel_config(new_type, incoming, existing_plain)
        except notification_service.ChannelConfigError as e:
            raise HTTPException(status_code=400, detail=str(e))
        ch.channel_type = new_type
        ch.webhook_url = None
    elif "channel_type" in payload and payload["channel_type"] is not None:
        ch.channel_type = new_type
    if config_touched and ch.config is None:
        raise HTTPException(status_code=400, detail="渠道配置不完整")
    db.commit()
    db.refresh(ch)
    return _serialize_channel(ch)


@router.delete("/channels/{channel_id}")
@audit_action("alert.channel.delete", "alert_channel")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def delete_channel(
    channel_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    ch = _get_channel_for_user(db, principal, channel_id, Perm.ALERT_WRITE)
    db.query(AlertOutbox).filter(AlertOutbox.channel_id == ch.id).delete(synchronize_session=False)
    db.query(AlertRuleChannel).filter(AlertRuleChannel.channel_id == ch.id).delete(synchronize_session=False)
    db.delete(ch)
    db.commit()
    return {"message": "通道已删除"}


@router.post("/channels/{channel_id}/test")
@audit_action("alert.channel.test", "alert_channel")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def test_channel(
    channel_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    ch = _get_channel_for_user(db, principal, channel_id, Perm.ALERT_WRITE)
    payload = notification_service.build_test_payload(ch)
    try:
        notification_service.send_channel_payload(ch, payload)
        return {"success": True, "detail": "测试通知已发送", "channel_id": ch.id}
    except Exception as e:
        return {"success": False, "detail": str(e), "channel_id": ch.id}


# ==================== 记录接口 ====================

def _get_record_for_user(db: Session, p: Principal, record_id: int, perm: str = Perm.ALERT_READ) -> AlertRecord:
    rec = db.query(AlertRecord).filter(AlertRecord.id == record_id).first()
    if rec is None:
        raise HTTPException(status_code=404, detail="告警记录不存在")
    team_id = rec.team_id
    if team_id is None and rec.rule_id:
        rule = db.query(AlertRule).filter(AlertRule.id == rec.rule_id).first()
        if rule is not None:
            team_id = rule.team_id
    if team_id is None:
        if not p.has(Perm.PLATFORM_ALERTS):
            _deny_not_found(p, perm, None, ("alert_record", rec.id), "告警记录不存在")
        if perm != Perm.ALERT_READ:
            authorize(p, Perm.PLATFORM_ALERTS, resource=("alert_record", rec.id))
        return rec
    if not p.has(Perm.ALERT_READ, team_id):
        _deny_not_found(p, perm, team_id, ("alert_record", rec.id), "告警记录不存在")
    if perm != Perm.ALERT_READ:
        authorize(p, perm, team_id, resource=("alert_record", rec.id))
    p.audit_state["team_id"] = team_id
    return rec


def _parse_dt_param(value: Optional[datetime], end_of_day: bool = False) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is not None:
        value = value.astimezone(TZ_CN).replace(tzinfo=None)
    return value


@router.get("/records")
@requires(Perm.ALERT_READ)
async def list_records(
    status_value: Optional[str] = Query(None, alias="status"),
    rule_id: Optional[int] = None,
    severity: Optional[str] = None,
    team_id: Optional[int] = None,
    acknowledged: Optional[bool] = None,
    event_type: Optional[str] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    authorize(principal, Perm.ALERT_READ)
    skip, limit = clamp_pagination(skip, limit, default_limit=50)
    q = db.query(AlertRecord)
    if team_id is not None:
        if not principal.has(Perm.ALERT_READ, team_id):
            raise HTTPException(status_code=404, detail="团队不存在")
        q = q.filter(AlertRecord.team_id == team_id)
    else:
        team_ids = principal.team_ids_with(Perm.ALERT_READ)
        if team_ids is not None:
            if not team_ids:
                return {"total": 0, "items": []}
            q = q.filter(AlertRecord.team_id.in_(team_ids))
    if status_value:
        if status_value not in ("firing", "resolved"):
            raise HTTPException(status_code=400, detail="status 只能是 firing 或 resolved")
        q = q.filter(AlertRecord.status == status_value)
    if rule_id is not None:
        q = q.filter(AlertRecord.rule_id == rule_id)
    if severity:
        try:
            sev = AlertSeverity(severity)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"不支持的严重级别: {severity}")
        q = q.filter(AlertRecord.severity == sev)
    if acknowledged is not None:
        q = q.filter(AlertRecord.acknowledged == acknowledged)
    if event_type:
        q = q.filter(AlertRecord.event_type == event_type)
    start_dt = _parse_dt_param(start_time or start)
    end_dt = _parse_dt_param(end_time or end)
    if start_dt is not None:
        q = q.filter(AlertRecord.created_at >= start_dt)
    if end_dt is not None:
        q = q.filter(AlertRecord.created_at <= end_dt)
    total = q.count()
    rows = q.order_by(AlertRecord.created_at.desc(), AlertRecord.id.desc()).offset(skip).limit(limit).all()
    return {"total": total, "items": [_serialize_record(db, r) for r in rows]}


@router.post("/records/batch-ack")
@router.post("/records/batch_ack")
@router.post("/records/ack-batch")
@audit_action("alert.record.batch_ack", "alert_record")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def batch_acknowledge_records(
    data: BatchAckPayload,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    ids = data.ids if data.ids is not None else data.record_ids
    if not ids:
        raise HTTPException(status_code=400, detail="必须提供 ids")
    seen = []
    for rid in ids:
        try:
            rid = int(rid)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="无效的记录 ID")
        if rid not in seen:
            seen.append(rid)
    if len(seen) > 500:
        raise HTTPException(status_code=400, detail="单次最多确认 500 条记录")
    now = cn_now()
    records = []
    for rid in seen:
        records.append(_get_record_for_user(db, principal, rid, Perm.ALERT_WRITE))
    for rec in records:
        rec.acknowledged = True
        rec.acknowledged_by = principal.user.id
        rec.acknowledged_at = now
    db.commit()
    return {"updated": len(records), "ids": [r.id for r in records]}


@router.post("/records/{record_id}/ack")
@router.post("/records/{record_id}/acknowledge")
@audit_action("alert.record.ack", "alert_record")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def acknowledge_record(
    record_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rec = _get_record_for_user(db, principal, record_id, Perm.ALERT_WRITE)
    now = cn_now()
    if not rec.acknowledged:
        rec.acknowledged = True
        rec.acknowledged_by = principal.user.id
        rec.acknowledged_at = now
        db.commit()
        db.refresh(rec)
    return _serialize_record(db, rec)


@router.post("/records/{record_id}/resolve")
@audit_action("alert.record.resolve", "alert_record")
@requires(Perm.ALERT_WRITE, Perm.PLATFORM_ALERTS)
async def resolve_alert_record(
    record_id: int,
    data: Optional[ResolvePayload] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rec = _get_record_for_user(db, principal, record_id, Perm.ALERT_WRITE)
    resolve_record(db, rec, resolved_by=principal.user.id, now=cn_now(), notify=True)
    db.commit()
    db.refresh(rec)
    return _serialize_record(db, rec)

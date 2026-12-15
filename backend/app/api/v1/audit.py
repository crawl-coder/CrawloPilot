"""
操作审计 API

GET /audit/logs → {total, items, skip, limit}
- 平台管理员看全部；有 audit:read 的团队成员（maintainer 起）只看本团队（team_id 属于这些团队）的记录。
- 筛选：时间（start / end）、操作者（user_id / username）、动作（action，以 .* 结尾时按前缀匹配）、
  资源（resource_type / resource_id）、团队（team_id）、结果（result：success / denied / failed）。
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require
from app.core.pagination import clamp_pagination
from app.core.permissions import Perm, Principal, requires
from app.models import AuditLog

router = APIRouter(prefix="/audit", tags=["操作审计"])


def _out(r: AuditLog) -> dict:
    return {
        "id": r.id,
        "actor_type": r.actor_type,
        "user_id": r.user_id,
        "username": r.username,
        "token_id": r.token_id,
        "team_id": r.team_id,
        "action": r.action,
        "result": r.result,
        "resource_type": r.resource_type,
        "resource_id": r.resource_id,
        "resource_name": r.resource_name,
        "changes": r.changes,
        "method": r.method,
        "path": r.path,
        "ip": r.ip,
        "user_agent": r.user_agent,
        "request_id": r.request_id,
        "detail": r.detail,
        "created_at": r.created_at,
    }


@router.get("/logs")
@requires(Perm.AUDIT_READ)
async def list_audit_logs(
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    action: Optional[str] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    team_id: Optional[int] = None,
    result: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.AUDIT_READ)),
):
    skip, limit = clamp_pagination(skip, limit, default_limit=50)
    q = db.query(AuditLog)
    visible = principal.team_ids_with(Perm.AUDIT_READ)
    if visible is not None:
        if team_id is not None and team_id not in visible:
            raise HTTPException(status_code=404, detail="团队不存在")
        q = q.filter(AuditLog.team_id.in_(visible or {0}))
    if team_id is not None:
        q = q.filter(AuditLog.team_id == team_id)
    if start:
        q = q.filter(AuditLog.created_at >= start)
    if end:
        q = q.filter(AuditLog.created_at <= end)
    if user_id:
        q = q.filter(AuditLog.user_id == user_id)
    if username:
        q = q.filter(AuditLog.username.ilike(f"%{username}%"))
    if action:
        if action.endswith(".*"):
            q = q.filter(AuditLog.action.like(f"{action[:-2]}.%"))
        else:
            q = q.filter(AuditLog.action == action)
    if resource_type:
        q = q.filter(AuditLog.resource_type == resource_type)
    if resource_id:
        q = q.filter(AuditLog.resource_id == str(resource_id))
    if result:
        q = q.filter(AuditLog.result == result)
    total = q.count()
    rows = q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).offset(skip).limit(limit).all()
    return {"total": total, "items": [_out(r) for r in rows], "skip": skip, "limit": limit}

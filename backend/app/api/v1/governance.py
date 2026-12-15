"""
升级待办（V3 P5，计划第 7 节 P5"仍指向没有 Agent 的服务器的调度自动暂停并列出待办"）

``GET /api/v1/governance/todos[?team_id=]``

- platform:system（平台管理员）：不带 team_id 看全平台（含共享服务器 / 旧节点、平台与个人凭据、
  平台级告警规则、用户口令计数）；带 team_id 只看该团队；
- 团队 maintainer 起（audit:read）：只看自己有 audit:read 的团队（带 team_id 时只看该团队，
  看不见该团队 404）；不含平台级资源；
- 其他人 403。

返回 ``{legacy_executors, scope, team_ids, total, items:[{key, title, count, suggestion, platform_only,
items:[{id, name, team_id, team_name, suggestion, ...}]}]}``，规则见 services/governance.py。
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.permissions import Perm, Principal, mark_denied, requires
from app.services.governance import collect_todos

router = APIRouter(prefix="/governance", tags=["治理"])


@router.get("/todos")
@requires(Perm.PLATFORM_SYSTEM, Perm.AUDIT_READ)
def governance_todos(
    team_id: Optional[int] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    platform = principal.has(Perm.PLATFORM_SYSTEM)
    if team_id is not None:
        if not (platform or principal.has(Perm.AUDIT_READ, team_id)):
            mark_denied(principal, Perm.AUDIT_READ, team_id)
            raise HTTPException(status_code=404, detail="团队不存在")
        principal.audit_state["team_id"] = team_id
        return collect_todos(db, {int(team_id)}, platform=False)
    if platform:
        return collect_todos(db, None, platform=True)
    team_ids = principal.team_ids_with(Perm.AUDIT_READ) or set()
    if not team_ids:
        mark_denied(principal, Perm.AUDIT_READ)
        raise HTTPException(status_code=403, detail="没有权限（需要 platform:system 或团队的 audit:read）")
    return collect_todos(db, set(team_ids), platform=False)

"""
API Token 管理（平台管理员，platform:tokens）：查看全部 token、吊销任意 token。
个人 token 的增删查见 /auth/me/tokens。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.audit import AuditContext, audit_action, get_audit
from app.core.database import get_db
from app.core.dependencies import require
from app.core.permissions import Perm, Principal, requires
from app.core.time_utils import cn_now
from app.models import ApiToken
from app.schemas.user import ApiTokenOut

router = APIRouter(prefix="/tokens", tags=["API Token"])


@router.get("", response_model=List[ApiTokenOut])
@requires(Perm.PLATFORM_TOKENS)
async def list_tokens(
    user_id: Optional[int] = None,
    include_revoked: bool = False,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.PLATFORM_TOKENS)),
):
    q = db.query(ApiToken)
    if user_id:
        q = q.filter(ApiToken.user_id == user_id)
    if not include_revoked:
        q = q.filter(ApiToken.revoked_at.is_(None))
    return [ApiTokenOut.from_row(r) for r in q.order_by(ApiToken.created_at.desc(), ApiToken.id.desc()).all()]


@router.delete("/{token_id}")
@audit_action("token.revoke", "api_token")
@requires(Perm.PLATFORM_TOKENS)
async def revoke_token(
    token_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.PLATFORM_TOKENS)),
    audit: AuditContext = Depends(get_audit),
):
    row = db.query(ApiToken).filter(ApiToken.id == token_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Token 不存在")
    if row.revoked_at is None:
        row.revoked_at = cn_now()
        audit.log(resource=row, team_id=row.team_id, detail=f"owner_user_id={row.user_id}")
        db.commit()
    return {"message": "已吊销", "id": token_id}

"""
运行参数密钥管理 API（V3 P3，docs/v3-refactor-plan.md 4.2 / 6.2）

- 密钥 Fernet 加密存储（CREDENTIAL_ENCRYPTION_KEY，core.crypto），**只写不读**：
  创建 / 更新时接收 value，列表与详情永远只返回 has_value（不回显明文或密文）。
- 作用域：project_id 为空 = 团队级；否则为项目级（team_id 等于项目所属团队）。
- 权限：读需要 credential:read；写（创建 / 修改 / 删除）需要 credential:write
  （项目级经项目所属团队鉴权，看不见 / 跨团队返回 404，看得见但无权限返回 403）。
- env 中通过值 ``secret:<name>`` 引用（见 services/run_params.py）：
  项目级优先，其次团队级；只解析启用中的密钥。
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.access import ensure_team_permission, get_project_for_user
from app.core.audit import AuditContext, audit_action, get_audit
from app.core.crypto import encrypt_text
from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.permissions import Perm, Principal, authorize, mark_denied, requires
from app.models import Secret

router = APIRouter(prefix="/secrets", tags=["运行参数密钥"])


class SecretCreate(BaseModel):
    name: str
    value: str
    description: Optional[str] = None
    team_id: Optional[int] = None
    project_id: Optional[int] = None
    is_active: bool = True


class SecretUpdate(BaseModel):
    name: Optional[str] = None
    value: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None


class SecretOut(BaseModel):
    id: int
    team_id: int
    project_id: Optional[int] = None
    name: str
    description: Optional[str] = None
    is_active: bool = True
    has_value: bool = True
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def _to_out(secret: Secret) -> SecretOut:
    return SecretOut(
        id=secret.id,
        team_id=secret.team_id,
        project_id=secret.project_id,
        name=secret.name,
        description=secret.description,
        is_active=bool(secret.is_active),
        has_value=bool(secret.value_enc),
        created_by=secret.created_by,
        created_at=secret.created_at,
        updated_at=secret.updated_at,
    )


def _clean_name(name: Any) -> str:
    value = str(name or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="密钥名称不能为空")
    if len(value) > 128:
        raise HTTPException(status_code=400, detail="密钥名称过长（上限 128）")
    if any(c in value for c in ":\r\n\t ") or any(ord(c) < 0x20 for c in value):
        raise HTTPException(status_code=400, detail="密钥名称不能包含空白、冒号或控制字符")
    return value


def _clean_value(value: Any) -> str:
    if not isinstance(value, str) or value == "":
        raise HTTPException(status_code=400, detail="密钥值不能为空")
    return value


def _find_by_name(db: Session, team_id: int, project_id: Optional[int], name: str,
                  exclude_id: Optional[int] = None) -> Optional[Secret]:
    q = db.query(Secret).filter(Secret.team_id == team_id, Secret.name == name)
    if project_id is None:
        q = q.filter(Secret.project_id.is_(None))
    else:
        q = q.filter(Secret.project_id == project_id)
    if exclude_id is not None:
        q = q.filter(Secret.id != exclude_id)
    return q.first()


def _check_team_scope(db: Session, principal: Principal, team_id: int, perm: str) -> None:
    """团队级密钥鉴权：看不见 / 跨团队 404，看得见但无写权限 403。"""
    if not principal.permissions(team_id):
        mark_denied(principal, perm, team_id)
        raise HTTPException(status_code=404, detail="密钥不存在")
    authorize(principal, perm, team_id)


def _get_secret_for_user(db: Session, principal: Principal, secret_id: int, perm: str) -> Secret:
    secret = db.query(Secret).filter(Secret.id == secret_id).first()
    if secret is None:
        raise HTTPException(status_code=404, detail="密钥不存在")
    if secret.project_id is not None:
        # 项目级：复用项目鉴权（不可见 404 / 无权限 403）
        get_project_for_user(db, principal, secret.project_id, perm)
    else:
        _check_team_scope(db, principal, secret.team_id, perm)
    return secret


@router.get("", response_model=List[SecretOut])
@requires(Perm.CREDENTIAL_READ)
async def list_secrets(
    team_id: Optional[int] = None,
    project_id: Optional[int] = None,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """密钥列表（脱敏：只返回是否设置）。按项目过滤返回项目级密钥；按团队过滤返回团队级密钥。"""
    if project_id is not None:
        project = get_project_for_user(db, principal, project_id, Perm.CREDENTIAL_READ)
        if team_id is not None and int(team_id) != int(project.team_id):
            raise HTTPException(status_code=404, detail="团队不存在")
        query = db.query(Secret).filter(Secret.team_id == project.team_id,
                                        Secret.project_id == project.id)
    elif team_id is not None:
        ensure_team_permission(db, principal, team_id, Perm.CREDENTIAL_READ)
        query = db.query(Secret).filter(Secret.team_id == team_id, Secret.project_id.is_(None))
    else:
        team_ids = principal.team_ids_with(Perm.CREDENTIAL_READ)
        query = db.query(Secret)
        if team_ids is not None:
            if not team_ids:
                return []
            query = query.filter(Secret.team_id.in_(team_ids))
    if not include_inactive:
        query = query.filter(Secret.is_active == True)  # noqa: E712
    rows = query.order_by(Secret.team_id, Secret.project_id, Secret.name, Secret.id).all()
    return [_to_out(s) for s in rows]


@router.get("/{secret_id}", response_model=SecretOut)
@requires(Perm.CREDENTIAL_READ)
async def get_secret(
    secret_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    secret = _get_secret_for_user(db, principal, secret_id, Perm.CREDENTIAL_READ)
    return _to_out(secret)


@router.post("", response_model=SecretOut, status_code=status.HTTP_201_CREATED)
@audit_action("secret.create", "secret")
@requires(Perm.CREDENTIAL_WRITE)
async def create_secret(
    payload: SecretCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """创建密钥（需要 credential:write；项目级需对项目所属团队有该权限）。"""
    if payload.project_id is not None:
        project = get_project_for_user(db, principal, payload.project_id, Perm.CREDENTIAL_WRITE)
        if payload.team_id is not None and int(payload.team_id) != int(project.team_id):
            raise HTTPException(status_code=400, detail="team_id 与项目所属团队不一致")
        team_id, project_id = project.team_id, project.id
    elif payload.team_id is not None:
        team = ensure_team_permission(db, principal, payload.team_id, Perm.CREDENTIAL_WRITE)
        team_id, project_id = team.id, None
    else:
        raise HTTPException(status_code=400, detail="必须提供 team_id 或 project_id")

    name = _clean_name(payload.name)
    value = _clean_value(payload.value)
    if _find_by_name(db, team_id, project_id, name) is not None:
        raise HTTPException(status_code=400, detail="同作用域下已存在同名密钥")

    secret = Secret(
        team_id=team_id,
        project_id=project_id,
        name=name,
        value_enc=encrypt_text(value),
        description=payload.description,
        is_active=bool(payload.is_active),
        created_by=principal.user.id,
    )
    db.add(secret)
    db.flush()
    audit.log(resource=secret, team_id=team_id, changes={
        "name": {"from": None, "to": name},
        "project_id": {"from": None, "to": project_id},
        "value": {"from": None, "to": "***"},
    })
    db.commit()
    db.refresh(secret)
    return _to_out(secret)


@router.patch("/{secret_id}", response_model=SecretOut)
@audit_action("secret.update", "secret")
@requires(Perm.CREDENTIAL_WRITE)
async def update_secret(
    secret_id: int,
    payload: SecretUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """修改密钥（改名 / 改值 / 启停）。"""
    secret = _get_secret_for_user(db, principal, secret_id, Perm.CREDENTIAL_WRITE)
    data = payload.model_dump(exclude_unset=True)
    changes: Dict[str, Any] = {}

    if "name" in data and data["name"] is not None:
        new_name = _clean_name(data["name"])
        if new_name != secret.name:
            if _find_by_name(db, secret.team_id, secret.project_id, new_name, exclude_id=secret.id):
                raise HTTPException(status_code=400, detail="同作用域下已存在同名密钥")
            changes["name"] = {"from": secret.name, "to": new_name}
            secret.name = new_name
    if "value" in data and data["value"] is not None:
        value = _clean_value(data["value"])
        secret.value_enc = encrypt_text(value)
        changes["value"] = {"from": "***", "to": "***"}
    if "description" in data:
        if data["description"] != secret.description:
            changes["description"] = {"from": secret.description, "to": data["description"]}
        secret.description = data["description"]
    if "is_active" in data and data["is_active"] is not None:
        new_active = bool(data["is_active"])
        if new_active != bool(secret.is_active):
            changes["is_active"] = {"from": bool(secret.is_active), "to": new_active}
        secret.is_active = new_active

    audit.log(resource=secret, team_id=secret.team_id, changes=changes)
    db.commit()
    db.refresh(secret)
    return _to_out(secret)


@router.delete("/{secret_id}")
@audit_action("secret.delete", "secret")
@requires(Perm.CREDENTIAL_WRITE)
async def delete_secret(
    secret_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    secret = _get_secret_for_user(db, principal, secret_id, Perm.CREDENTIAL_WRITE)
    audit.log(resource=secret, team_id=secret.team_id, changes={
        "name": {"from": secret.name, "to": None}})
    db.delete(secret)
    db.commit()
    return {"message": "删除成功", "id": secret_id}

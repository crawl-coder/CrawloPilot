"""
Git 凭据管理 API（V3 P3 单表：scope = platform / team / personal）

- 列表 / 详情：所有登录用户可读（按可见范围过滤），输出脱敏（has_* 风格，不回显密文）
- 创建 / 更新 / 删除：
  - platform：仅平台管理员（platform:credentials，沿用 P0 规则）
  - team：团队成员（credential:write），跨团队 404
  - personal：仅所有者
- host：凭据允许使用的主机（小写主机名）；为空表示仅管理员可用
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core.access import ensure_team_permission
from app.core.audit import AuditContext, audit_action, get_audit
from app.core.crypto import encrypt_text
from app.core.database import get_db
from app.core.dependencies import get_principal, require
from app.core.permissions import Perm, Principal, authorize, mark_denied, requires, AUTHENTICATED
from app.models import GitCredential, Spider
from app.schemas.git_credential import (
    GitCredentialCreate, GitCredentialUpdate, GitCredentialOut,
)
from app.services.credential_service import SCOPES, normalize_host

router = APIRouter(prefix="/git-credentials", tags=["Git凭据"])


def _to_out(cred: GitCredential) -> GitCredentialOut:
    return GitCredentialOut(
        id=cred.id,
        name=cred.name,
        description=cred.description,
        scope=cred.scope or "platform",
        team_id=cred.team_id,
        owner_user_id=cred.owner_user_id,
        host=cred.host,
        auth_type=cred.auth_type,
        username=cred.username,
        default_branch=cred.default_branch,
        has_password=bool(cred.password),
        has_ssh_key=bool(cred.ssh_key),
        has_passphrase=bool(cred.passphrase),
        is_active=cred.is_active,
        created_by=cred.created_by,
        created_at=cred.created_at,
        updated_at=cred.updated_at,
    )


def _validate_payload(auth_type: str, password: str, ssh_key: str):
    if auth_type not in ("password", "ssh"):
        raise HTTPException(status_code=400, detail="认证方式仅支持 password 或 ssh")
    if auth_type == "password" and not password:
        raise HTTPException(status_code=400, detail="密码/Token 不能为空")
    if auth_type == "ssh" and not ssh_key:
        raise HTTPException(status_code=400, detail="SSH 私钥不能为空")


def _check_host(host: Optional[str]) -> Optional[str]:
    try:
        return normalize_host(host)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _clean_name(name: Optional[str]) -> str:
    value = str(name or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="凭据名称不能为空")
    if len(value) > 128:
        raise HTTPException(status_code=400, detail="凭据名称过长（上限 128）")
    return value


def _authorize_create(db: Session, principal: Principal, scope: str, team_id: Optional[int]) -> Optional[int]:
    """创建权限检查，返回规范化后的 team_id（platform/personal 为 None）"""
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail="scope 仅支持 personal / team / platform")
    if scope == "platform":
        if not principal.has(Perm.PLATFORM_CREDENTIALS):
            mark_denied(principal, Perm.PLATFORM_CREDENTIALS)
            raise HTTPException(status_code=403, detail="平台 Git 凭据只能由管理员创建")
        return None
    if scope == "team":
        if team_id is None:
            raise HTTPException(status_code=400, detail="team 作用域必须提供 team_id")
        team = ensure_team_permission(db, principal, team_id, Perm.CREDENTIAL_WRITE)
        return team.id
    return None  # personal


def _check_manage(db: Session, principal: Principal, cred: GitCredential) -> None:
    """检查当前用户能否修改 / 删除该凭据（不可见 404，可见但无权限 403）"""
    scope = cred.scope or "platform"
    if scope == "platform":
        if not principal.has(Perm.PLATFORM_CREDENTIALS):
            mark_denied(principal, Perm.PLATFORM_CREDENTIALS, resource=("git_credential", cred.id))
            raise HTTPException(status_code=403, detail="平台 Git 凭据只能由管理员管理")
        return
    if scope == "team":
        if cred.team_id is None:
            raise HTTPException(status_code=400, detail="团队 Git 凭据缺少 team_id")
        tid = int(cred.team_id)
        if not principal.has(Perm.CREDENTIAL_READ, tid):
            mark_denied(principal, Perm.CREDENTIAL_WRITE, tid, resource=("git_credential", cred.id))
            raise HTTPException(status_code=404, detail="凭据不存在")
        authorize(principal, Perm.CREDENTIAL_WRITE, tid, resource=("git_credential", cred.id))
        principal.audit_state["team_id"] = tid
        return
    if scope == "personal":
        if cred.owner_user_id is None or int(cred.owner_user_id) != int(principal.user.id):
            raise HTTPException(status_code=404, detail="凭据不存在")
        return
    raise HTTPException(status_code=400, detail=f"未知的 Git 凭据作用域：{scope}")


@router.get("", response_model=List[GitCredentialOut])
@requires(Perm.CREDENTIAL_READ)
async def list_git_credentials(
    include_inactive: bool = False,
    scope: Optional[str] = None,
    team_id: Optional[int] = None,
    host: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.CREDENTIAL_READ)),
):
    """Git 凭据列表（脱敏）；默认仅返回启用中的。个人凭据只对所有者可见。"""
    p = current_user
    query = db.query(GitCredential)
    if scope:
        if scope not in SCOPES:
            raise HTTPException(status_code=400, detail="scope 仅支持 personal / team / platform")
        query = query.filter(GitCredential.scope == scope)
    if team_id is not None:
        query = query.filter(GitCredential.team_id == team_id)
    if host:
        query = query.filter(GitCredential.host == host.strip().lower())
    if not include_inactive:
        query = query.filter(GitCredential.is_active == True)  # noqa: E712

    # 平台凭据：所有人可见（脱敏；引用仍需 platform:credentials）；团队凭据：有 credential:read 的团队
    # （平台管理员为全部团队）；个人凭据：只有所有者，管理员也不列出他人的个人凭据
    team_ids = p.team_ids_with(Perm.CREDENTIAL_READ)
    team_clause = (GitCredential.scope == "team") if team_ids is None else \
        and_(GitCredential.scope == "team", GitCredential.team_id.in_(sorted(team_ids) or [0]))
    query = query.filter(or_(
        GitCredential.scope == "platform",
        team_clause,
        and_(GitCredential.scope == "personal", GitCredential.owner_user_id == p.user.id),
    ))
    return [_to_out(c) for c in query.order_by(GitCredential.created_at.desc(), GitCredential.id.desc()).all()]


@router.post("", response_model=GitCredentialOut, status_code=status.HTTP_201_CREATED)
@audit_action("credential.create", "git_credential")
@requires(AUTHENTICATED, Perm.CREDENTIAL_WRITE, Perm.PLATFORM_CREDENTIALS)
async def create_git_credential(
    payload: GitCredentialCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """创建 Git 凭据（platform 仅管理员；team 需团队 credential:write；personal 任意用户）"""
    scope = (payload.scope or "platform").strip().lower()
    team_id = _authorize_create(db, principal, scope, payload.team_id)

    name = _clean_name(payload.name)
    if db.query(GitCredential).filter(GitCredential.name == name).first():
        raise HTTPException(status_code=400, detail="同名凭据已存在")
    host = _check_host(payload.host)
    _validate_payload(payload.auth_type, payload.password, payload.ssh_key)

    cred = GitCredential(
        name=name,
        description=payload.description,
        scope=scope,
        owner_user_id=principal.user.id if scope == "personal" else None,
        team_id=team_id if scope == "team" else None,
        host=host,
        auth_type=payload.auth_type,
        username=payload.username,
        password=encrypt_text(payload.password),
        ssh_key=encrypt_text(payload.ssh_key),
        passphrase=encrypt_text(payload.passphrase),
        default_branch=payload.default_branch,
        is_active=payload.is_active,
        created_by=principal.user.id,
    )
    db.add(cred)
    db.flush()
    create_changes = {
        "name": {"from": None, "to": name},
        "scope": {"from": None, "to": scope},
        "team_id": {"from": None, "to": team_id},
        "host": {"from": None, "to": host},
    }
    if payload.password:
        create_changes["password"] = {"from": None, "to": "***"}
    if payload.ssh_key:
        create_changes["ssh_key"] = {"from": None, "to": "***"}
    if payload.passphrase:
        create_changes["passphrase"] = {"from": None, "to": "***"}
    audit.log(resource=cred, team_id=team_id, changes=create_changes)
    db.commit()
    db.refresh(cred)
    return _to_out(cred)


@router.put("/{cred_id}", response_model=GitCredentialOut)
@router.patch("/{cred_id}", response_model=GitCredentialOut)
@audit_action("credential.update", "git_credential")
@requires(AUTHENTICATED, Perm.CREDENTIAL_WRITE, Perm.PLATFORM_CREDENTIALS)
async def update_git_credential(
    cred_id: int,
    payload: GitCredentialUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """更新 Git 凭据；秘密字段留空表示保留原值"""
    cred = db.query(GitCredential).filter(GitCredential.id == cred_id).first()
    if not cred:
        raise HTTPException(status_code=404, detail="凭据不存在")
    _check_manage(db, principal, cred)
    data = payload.model_dump(exclude_unset=True)

    new_scope = (data.get("scope") or cred.scope or "platform").strip().lower()
    new_team_id = data.get("team_id", cred.team_id)
    if new_scope not in SCOPES:
        raise HTTPException(status_code=400, detail="scope 仅支持 personal / team / platform")
    if new_scope != (cred.scope or "platform") or ("team_id" in data and data["team_id"] != cred.team_id):
        if new_scope == "platform":
            if not principal.has(Perm.PLATFORM_CREDENTIALS):
                raise HTTPException(status_code=403, detail="平台 Git 凭据只能由管理员设置")
            new_team_id = None
        elif new_scope == "team":
            if new_team_id is None:
                raise HTTPException(status_code=400, detail="team 作用域必须提供 team_id")
            team = ensure_team_permission(db, principal, new_team_id, Perm.CREDENTIAL_WRITE)
            new_team_id = team.id
        else:
            if cred.owner_user_id is not None and int(cred.owner_user_id) != int(principal.user.id) \
                    and not principal.has(Perm.PLATFORM_CREDENTIALS):
                raise HTTPException(status_code=403, detail="不能把他人凭据改为个人凭据")
            new_team_id = None
    if "host" in data:
        new_host = _check_host(data["host"])
    else:
        new_host = cred.host

    new_name = cred.name
    if "name" in data and data["name"] is not None:
        new_name = _clean_name(data["name"])
        if new_name != cred.name:
            if db.query(GitCredential).filter(GitCredential.name == new_name,
                                              GitCredential.id != cred.id).first():
                raise HTTPException(status_code=400, detail="同名凭据已存在")

    new_auth_type = data.get("auth_type") or cred.auth_type
    _validate_payload(
        new_auth_type,
        data.get("password") or ("x" if cred.password else ""),
        data.get("ssh_key") or ("x" if cred.ssh_key else ""),
    )

    changes = {}
    for key in ("name", "description", "scope", "team_id", "host", "auth_type", "username",
                "default_branch", "is_active"):
        if key in data:
            new_value = data[key]
            if key == "name":
                new_value = new_name
            elif key == "scope":
                new_value = new_scope
            elif key == "team_id":
                new_value = new_team_id
            elif key == "host":
                new_value = new_host
            elif key == "auth_type":
                new_value = new_auth_type
            old_value = getattr(cred, key)
            if old_value != new_value:
                changes[key] = {"from": old_value, "to": new_value}

    cred.name = new_name
    cred.auth_type = new_auth_type
    for key in ("description", "username", "default_branch"):
        if key in data:
            setattr(cred, key, data[key])
    if "is_active" in data and data["is_active"] is not None:
        cred.is_active = bool(data["is_active"])
    cred.scope = new_scope
    cred.team_id = new_team_id if new_scope == "team" else None
    if new_scope == "personal":
        cred.owner_user_id = cred.owner_user_id if cred.owner_user_id is not None else principal.user.id
    else:
        cred.owner_user_id = None
    cred.host = new_host
    if data.get("password"):
        cred.password = encrypt_text(data["password"])
        changes["password"] = {"from": "***", "to": "***"}
    if data.get("ssh_key"):
        cred.ssh_key = encrypt_text(data["ssh_key"])
        changes["ssh_key"] = {"from": "***", "to": "***"}
    if data.get("passphrase"):
        cred.passphrase = encrypt_text(data["passphrase"])
        changes["passphrase"] = {"from": "***", "to": "***"}

    audit.log(resource=cred, team_id=cred.team_id, changes=changes)
    db.commit()
    db.refresh(cred)
    return _to_out(cred)


@router.delete("/{cred_id}")
@audit_action("credential.delete", "git_credential")
@requires(AUTHENTICATED, Perm.CREDENTIAL_WRITE, Perm.PLATFORM_CREDENTIALS)
async def delete_git_credential(
    cred_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """删除 Git 凭据；被爬虫引用时拒绝删除"""
    cred = db.query(GitCredential).filter(GitCredential.id == cred_id).first()
    if not cred:
        raise HTTPException(status_code=404, detail="凭据不存在")
    _check_manage(db, principal, cred)

    ref_count = db.query(Spider).filter(Spider.git_credential_id == cred_id).count()
    if ref_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"该凭据正被 {ref_count} 个爬虫引用，请先解除引用或改为停用",
        )
    audit.log(resource=cred, team_id=cred.team_id)
    db.delete(cred)
    db.commit()
    return {"message": "删除成功"}

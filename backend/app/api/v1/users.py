"""
用户管理 API 路由（全部端点需要 platform:users，即平台管理员）

V3 P1：
- 平台管理员由 is_superuser 表达（旧的 role / user_role 表不再读取）；
- 账号状态 status：active / disabled / pending（自助注册待审批）；
- 编辑用户时可整体替换其团队归属（teams=[{team_id, role}]）；
- 禁用、重置密码会令该用户已签发的登录 token 全部失效；重置密码后首次登录必须改密；
- 必须保留至少一个启用的平台管理员。
"""
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload
from typing import Optional

from app.core.audit import AuditContext, audit_action, diff_changes, get_audit
from app.core.database import get_db
from app.core.dependencies import require
from app.core.permissions import Perm, Principal, requires
from app.core.security import get_password_hash
from app.core.time_utils import cn_now
from app.models import TeamMember, User, UserStatus
from app.schemas.user import ApproveRequest, TeamAssignment, UserCreate, UserOut, UserUpdate
from app.services.account_service import (
    check_password_policy, ensure_superuser_remains, replace_memberships, set_password, set_status,
)

router = APIRouter(prefix="/users", tags=["用户管理"])

logger = logging.getLogger(__name__)

require_user_admin = require(Perm.PLATFORM_USERS)


class ResetPasswordRequest(BaseModel):
    new_password: str


def _get_user(db: Session, user_id: int) -> User:
    user = (
        db.query(User).options(joinedload(User.teams).joinedload(TeamMember.team))
        .filter(User.id == user_id).first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    return user


def _ensure_admin_remains(db: Session, target: User, will_be_active: bool, will_be_admin: bool):
    """兼容旧名：修改 target 后系统必须至少保留一个启用的平台管理员"""
    ensure_superuser_remains(db, target, will_be_active=will_be_active, will_be_superuser=will_be_admin)


# ==================== 用户管理 ====================


@router.get("")
@requires(Perm.PLATFORM_USERS)
async def list_users(
    skip: int = 0,
    limit: int = 20,
    username: Optional[str] = None,
    status_: Optional[str] = Query(None, alias="status", description="active / disabled / pending"),
    is_active: Optional[bool] = None,
    team_id: Optional[int] = None,
    is_superuser: Optional[bool] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
):
    """用户列表（分页；可按用户名、状态（含"待审批"）、团队、是否管理员筛选）"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    query = db.query(User)
    if username:
        query = query.filter(User.username.contains(username))
    if status_:
        try:
            query = query.filter(User.status == UserStatus(status_))
        except ValueError:
            raise HTTPException(status_code=400, detail="status 只能是 active / disabled / pending")
    elif is_active is not None:
        query = query.filter(User.status == UserStatus.ACTIVE) if is_active \
            else query.filter(User.status != UserStatus.ACTIVE)
    if team_id:
        query = query.filter(User.teams.any(TeamMember.team_id == team_id))
    if is_superuser is not None:
        query = query.filter(User.is_superuser == is_superuser)

    total = query.count()
    users = (
        query.options(joinedload(User.teams).joinedload(TeamMember.team))
        .order_by(User.created_at.desc(), User.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return {
        "total": total,
        "items": [UserOut.from_user(u) for u in users],
        "skip": skip,
        "limit": limit,
    }


@router.get("/{user_id}", response_model=UserOut)
@requires(Perm.PLATFORM_USERS)
async def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
):
    """获取用户详情"""
    return UserOut.from_user(_get_user(db, user_id))


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
@audit_action("user.create", "user")
@requires(Perm.PLATFORM_USERS)
async def create_user(
    user_data: UserCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
    audit: AuditContext = Depends(get_audit),
):
    """创建用户（可同时指定团队归属与是否平台管理员）"""
    check_password_policy(user_data.password)
    if db.query(User).filter(User.username == user_data.username).first():
        raise HTTPException(status_code=400, detail="用户名已存在")
    # 邮箱可选；为空时跳过，避免 IS NULL 误判重复
    if user_data.email and db.query(User).filter(User.email == user_data.email).first():
        raise HTTPException(status_code=400, detail="邮箱已被注册")

    new_user = User(
        username=user_data.username,
        email=user_data.email,
        full_name=user_data.full_name,
        password_hash=get_password_hash(user_data.password),
        password_changed_at=cn_now(),
        status=UserStatus.ACTIVE,
        is_superuser=bool(user_data.is_superuser),
        must_change_password=bool(user_data.must_change_password),
    )
    db.add(new_user)
    db.flush()
    changes = {
        "status": {"from": None, "to": "active"},
        "is_superuser": {"from": None, "to": bool(user_data.is_superuser)},
        "password": "***",
    }
    if user_data.teams:
        changes.update(replace_memberships(db, new_user, user_data.teams, invited_by=principal.user.id))
    audit.log(resource=new_user, changes=changes)
    db.commit()
    return UserOut.from_user(_get_user(db, new_user.id))


@router.put("/{user_id}", response_model=UserOut)
@audit_action("user.update", "user")
@requires(Perm.PLATFORM_USERS)
async def update_user(
    user_id: int,
    user_data: UserUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
    audit: AuditContext = Depends(get_audit),
):
    """更新用户：资料、状态（active/disabled）、是否平台管理员、团队归属（整体替换）"""
    user = _get_user(db, user_id)
    data = user_data.model_dump(exclude_unset=True, exclude={"teams", "status", "is_active", "is_superuser"})

    new_status = user.status
    if user_data.status is not None:
        if user_data.status not in (UserStatus.ACTIVE.value, UserStatus.DISABLED.value):
            raise HTTPException(status_code=400, detail="status 只能改为 active 或 disabled（待审批请用审批接口）")
        new_status = UserStatus(user_data.status)
    elif user_data.is_active is not None:
        new_status = UserStatus.ACTIVE if user_data.is_active else UserStatus.DISABLED
    new_superuser = user.is_superuser if user_data.is_superuser is None else bool(user_data.is_superuser)

    if user.id == principal.user.id:
        if new_status != UserStatus.ACTIVE:
            raise HTTPException(status_code=400, detail="不能停用自己的账号")
        if not new_superuser:
            raise HTTPException(status_code=400, detail="不能移除自己的管理员身份")
    ensure_superuser_remains(db, user, will_be_active=new_status == UserStatus.ACTIVE,
                             will_be_superuser=new_superuser)
    if data.get("email") and db.query(User).filter(User.email == data["email"], User.id != user.id).first():
        raise HTTPException(status_code=400, detail="邮箱已被注册")

    changes = diff_changes(user, {**data, "is_superuser": new_superuser})
    if new_status != user.status:
        changes["status"] = {"from": user.status.value, "to": new_status.value}
    for key, value in data.items():
        setattr(user, key, value)
    if new_superuser != bool(user.is_superuser):
        user.is_superuser = new_superuser
    set_status(user, new_status)
    if user_data.teams is not None:
        changes.update(replace_memberships(db, user, user_data.teams, invited_by=principal.user.id))

    audit.log(resource=user, changes=changes)
    db.commit()
    db.expire_all()
    return UserOut.from_user(_get_user(db, user_id))


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
@audit_action("user.disable", "user")
@requires(Perm.PLATFORM_USERS)
async def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
    audit: AuditContext = Depends(get_audit),
):
    """停用用户（不物理删除：审计与任务历史仍引用该用户）"""
    if user_id == principal.user.id:
        raise HTTPException(status_code=400, detail="不能停用自己的账号")
    user = _get_user(db, user_id)
    ensure_superuser_remains(db, user, will_be_active=False, will_be_superuser=user.is_superuser)
    old = user.status.value
    set_status(user, UserStatus.DISABLED)
    audit.log(resource=user, changes={"status": {"from": old, "to": "disabled"}})
    db.commit()
    return None


@router.post("/{user_id}/reset-password")
@audit_action("user.password.reset", "user")
@requires(Perm.PLATFORM_USERS)
async def reset_password(
    user_id: int,
    body: Optional[ResetPasswordRequest] = Body(None),
    new_password: Optional[str] = Query(None, deprecated=True,
                                        description="已弃用：请改用请求体 {\"new_password\": ...}"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
    audit: AuditContext = Depends(get_audit),
):
    """重置用户密码（新密码放在请求体里：{"new_password": "..."}）。

    该用户已签发的登录 token 全部失效，下次登录后必须先修改密码（重置自己的密码时除外）。
    兼容：本版本仍接受 query 参数 new_password（会出现在访问日志与代理日志里），下一个版本移除。"""
    password = body.new_password if body else None
    if password is None and new_password is not None:
        logger.warning("reset-password 通过 query 参数传递新密码，该方式已弃用，请改用请求体（下个版本移除）")
        password = new_password
    if password is None:
        raise HTTPException(status_code=422, detail="缺少 new_password")
    check_password_policy(password)

    user = _get_user(db, user_id)
    set_password(user, password, must_change=user.id != principal.user.id)
    audit.log(resource=user, changes={"password": "***", "must_change_password": user.must_change_password})
    db.commit()
    return {"message": "密码重置成功"}


@router.post("/{user_id}/toggle-status")
@audit_action("user.status.toggle", "user")
@requires(Perm.PLATFORM_USERS)
async def toggle_user_status(
    user_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
    audit: AuditContext = Depends(get_audit),
):
    """切换用户启用 / 停用（待审批的用户请用审批接口）"""
    if user_id == principal.user.id:
        raise HTTPException(status_code=400, detail="不能禁用自己")
    user = _get_user(db, user_id)
    if user.status == UserStatus.PENDING:
        raise HTTPException(status_code=400, detail="该用户待审批，请使用审批接口")
    target = UserStatus.DISABLED if user.status == UserStatus.ACTIVE else UserStatus.ACTIVE
    ensure_superuser_remains(db, user, will_be_active=target == UserStatus.ACTIVE,
                             will_be_superuser=user.is_superuser)
    old = user.status.value
    set_status(user, target)
    audit.log(resource=user, changes={"status": {"from": old, "to": target.value}})
    db.commit()
    return {"message": "用户状态已更新", "status": target.value, "is_active": target == UserStatus.ACTIVE}


@router.post("/{user_id}/approve", response_model=UserOut)
@audit_action("user.approve", "user")
@requires(Perm.PLATFORM_USERS)
async def approve_user(
    user_id: int,
    body: Optional[ApproveRequest] = Body(None),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user_admin),
    audit: AuditContext = Depends(get_audit),
):
    """审批自助注册的账号：pending → active，可同时加入一个团队（默认 viewer）"""
    user = _get_user(db, user_id)
    if user.status != UserStatus.PENDING:
        raise HTTPException(status_code=400, detail="该用户不是待审批状态")
    set_status(user, UserStatus.ACTIVE)
    changes = {"status": {"from": "pending", "to": "active"}}
    team_id = None
    if body is not None and body.team_id is not None:
        team_id = body.team_id
        changes.update(replace_memberships(
            db, user, [TeamAssignment(team_id=body.team_id, role=body.role)], invited_by=principal.user.id))
    audit.log(resource=user, changes=changes, team_id=team_id)
    db.commit()
    db.expire_all()
    return UserOut.from_user(_get_user(db, user_id))

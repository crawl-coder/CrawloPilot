"""
用户管理 API 路由（全部端点仅 admin 可用）
"""
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload
from typing import List, Optional
from app.core.database import get_db
from app.core.dependencies import require_admin
from app.core.security import get_password_hash, password_policy_error
from app.models import User, Role
from app.schemas.user import UserCreate, UserUpdate, UserInDB, RoleSimple

router = APIRouter(prefix="/users", tags=["用户管理"])

logger = logging.getLogger(__name__)


class ResetPasswordRequest(BaseModel):
    new_password: str


def _check_password(password: Optional[str]):
    err = password_policy_error(password)
    if err:
        raise HTTPException(status_code=400, detail=err)


def _has_admin_role(user: User) -> bool:
    return any(r.name == "admin" for r in (user.roles or []))


def _ensure_admin_remains(db: Session, target: User, will_be_active: bool, will_be_admin: bool):
    """修改 target 后系统必须至少保留一个启用的管理员"""
    if will_be_active and will_be_admin:
        return
    if not (target.is_active and _has_admin_role(target)):
        return  # target 本来就不是启用的管理员，不影响
    others = (
        db.query(User)
        .filter(User.id != target.id, User.is_active == True)  # noqa: E712
        .filter(User.roles.any(Role.name == "admin"))
        .count()
    )
    if others == 0:
        raise HTTPException(status_code=400, detail="系统至少需要保留一个启用的管理员")


# ==================== 角色管理 ====================

@router.get("/roles", response_model=List[RoleSimple])
async def get_roles(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """获取所有角色列表"""
    roles = db.query(Role).all()
    return roles


# ==================== 用户管理 ====================


@router.get("")
async def list_users(
    skip: int = 0,
    limit: int = 20,
    username: Optional[str] = None,
    is_active: Optional[bool] = None,
    role_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """获取用户列表(带分页)"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    query = db.query(User).options(joinedload(User.roles))
    
    # 过滤条件
    if username:
        query = query.filter(User.username.contains(username))
    if is_active is not None:
        query = query.filter(User.is_active == is_active)
    if role_id:
        query = query.filter(User.roles.any(Role.id == role_id))
    
    total = query.count()
    users = (
        query.order_by(User.created_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return {
        "total": total,
        "items": [UserInDB.model_validate(u) for u in users],
        "skip": skip,
        "limit": limit,
    }


@router.get("/{user_id}", response_model=UserInDB)
async def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """获取用户详情"""
    user = db.query(User).options(joinedload(User.roles)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    return user


@router.post("", response_model=UserInDB, status_code=status.HTTP_201_CREATED)
async def create_user(
    user_data: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """创建用户"""
    _check_password(user_data.password)
    # 检查用户名是否已存在
    existing_user = db.query(User).filter(User.username == user_data.username).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="用户名已存在")
    
    # 检查邮箱是否已存在（邮箱可选；为空时跳过，避免 IS NULL 误判重复）
    if user_data.email:
        existing_email = db.query(User).filter(User.email == user_data.email).first()
        if existing_email:
            raise HTTPException(status_code=400, detail="邮箱已被注册")
    
    # 验证角色是否存在
    roles = []
    if user_data.role_ids:
        roles = db.query(Role).filter(Role.id.in_(user_data.role_ids)).all()
        if len(roles) != len(user_data.role_ids):
            raise HTTPException(status_code=400, detail="部分角色不存在")
    
    # 创建新用户
    new_user = User(
        username=user_data.username,
        email=user_data.email,
        full_name=user_data.full_name,
        password_hash=get_password_hash(user_data.password),
        is_active=True,
        roles=roles
    )
    
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    
    return new_user


@router.put("/{user_id}", response_model=UserInDB)
async def update_user(
    user_id: int,
    user_data: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """更新用户信息"""
    user = db.query(User).options(joinedload(User.roles)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    update_data = user_data.model_dump(exclude_unset=True, exclude={'role_ids'})

    new_roles = None
    if user_data.role_ids is not None:
        new_roles = db.query(Role).filter(Role.id.in_(user_data.role_ids)).all()
        if len(new_roles) != len(user_data.role_ids):
            raise HTTPException(status_code=400, detail="部分角色不存在")

    will_be_active = update_data["is_active"] if update_data.get("is_active") is not None else user.is_active
    will_be_admin = any(r.name == "admin" for r in new_roles) if new_roles is not None else _has_admin_role(user)
    if user.id == current_user.id:
        if not will_be_active:
            raise HTTPException(status_code=400, detail="不能停用自己的账号")
        if not will_be_admin:
            raise HTTPException(status_code=400, detail="不能移除自己的管理员角色")
    _ensure_admin_remains(db, user, will_be_active, will_be_admin)

    # 更新基本字段
    for key, value in update_data.items():
        if key == "is_active" and value is None:
            continue
        setattr(user, key, value)

    # 更新角色
    if new_roles is not None:
        user.roles = new_roles
    
    db.commit()
    db.refresh(user)
    
    return user


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """删除用户"""
    # 不允许删除自己
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能删除自己的账号")
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    _ensure_admin_remains(db, user, will_be_active=False, will_be_admin=_has_admin_role(user))

    # 软删除：设置为不活跃
    user.is_active = False
    db.commit()
    
    return None


@router.post("/{user_id}/reset-password")
async def reset_password(
    user_id: int,
    body: Optional[ResetPasswordRequest] = Body(None),
    new_password: Optional[str] = Query(None, deprecated=True,
                                        description="已弃用：请改用请求体 {\"new_password\": ...}"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """重置用户密码（新密码放在请求体里：{"new_password": "..."}）

    兼容：本版本仍接受 query 参数 new_password（会出现在访问日志与代理日志里），
    下一个版本移除。"""
    password = body.new_password if body else None
    if password is None and new_password is not None:
        logger.warning("reset-password 通过 query 参数传递新密码，该方式已弃用，请改用请求体（下个版本移除）")
        password = new_password
    if password is None:
        raise HTTPException(status_code=422, detail="缺少 new_password")
    _check_password(password)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")

    # 更新密码
    user.password_hash = get_password_hash(password)
    db.commit()
    
    return {"message": "密码重置成功"}


@router.post("/{user_id}/toggle-status")
async def toggle_user_status(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin)
):
    """切换用户启用/禁用状态"""
    # 不允许禁用自己
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能禁用自己")
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    _ensure_admin_remains(db, user, will_be_active=not user.is_active, will_be_admin=_has_admin_role(user))

    user.is_active = not user.is_active
    db.commit()
    db.refresh(user)
    
    return {
        "message": "用户状态已更新",
        "is_active": user.is_active
    }

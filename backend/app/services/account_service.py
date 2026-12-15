"""
账号与团队的公共逻辑（V3 P1）：改密、状态变更、团队成员约束、/auth/me 载荷。
"""
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.auth import revoke_user_sessions
from app.core.permissions import (
    PERMISSION_LABELS, PLATFORM_PERMISSIONS, ROLE_PERMISSIONS, ROLE_RANK, Perm, Principal, TeamRole,
)
from app.core.security import get_password_hash, password_policy_error
from app.core.time_utils import cn_now
from app.models import Team, TeamMember, User, UserStatus


def check_password_policy(password: Optional[str]) -> None:
    err = password_policy_error(password)
    if err:
        raise HTTPException(status_code=400, detail=err)


def set_password(user: User, password: str, *, must_change: bool = False) -> None:
    """设置新密码：旧 JWT 全部失效；清除锁定"""
    check_password_policy(password)
    user.password_hash = get_password_hash(password)
    user.password_changed_at = cn_now()
    user.must_change_password = must_change
    user.failed_login_count = 0
    user.locked_until = None
    revoke_user_sessions(user)


def set_status(user: User, new_status) -> None:
    new_status = UserStatus(new_status)
    if user.status == new_status:
        return
    user.status = new_status
    if new_status != UserStatus.ACTIVE:
        revoke_user_sessions(user)


# ==================== 平台管理员保护 ====================

def ensure_superuser_remains(db: Session, target: User, *, will_be_active: bool, will_be_superuser: bool) -> None:
    """修改 target 后系统必须至少保留一个启用的平台管理员"""
    if will_be_active and will_be_superuser:
        return
    if not (target.status == UserStatus.ACTIVE and target.is_superuser):
        return
    others = (
        db.query(User)
        .filter(User.id != target.id, User.status == UserStatus.ACTIVE, User.is_superuser == True)  # noqa: E712
        .count()
    )
    if others == 0:
        raise HTTPException(status_code=400, detail="系统至少需要保留一个启用的管理员")


# ==================== 团队成员 ====================

def owner_count(db: Session, team_id: int, exclude_user_id: Optional[int] = None) -> int:
    q = db.query(TeamMember).filter(TeamMember.team_id == team_id, TeamMember.role == TeamRole.OWNER)
    if exclude_user_id is not None:
        q = q.filter(TeamMember.user_id != exclude_user_id)
    return q.count()


def ensure_owner_remains(db: Session, team_id: int, user_id: int, new_role: Optional[TeamRole]) -> None:
    """把 user 在 team 的角色改成 new_role（None 表示移出）后，团队必须至少保留一个 owner"""
    member = db.query(TeamMember).filter(TeamMember.team_id == team_id, TeamMember.user_id == user_id).first()
    if member is None or TeamRole(member.role) != TeamRole.OWNER:
        return
    if new_role == TeamRole.OWNER:
        return
    if owner_count(db, team_id, exclude_user_id=user_id) == 0:
        raise HTTPException(status_code=400, detail="团队至少需要保留一个 owner")


def replace_memberships(db: Session, user: User, assignments: Iterable, *, invited_by: Optional[int]) -> dict:
    """整体替换用户的团队归属（管理员编辑用户时）。返回 changes。"""
    wanted = {}
    for a in assignments:
        wanted[int(a.team_id)] = TeamRole(a.role)
    teams = {t.id: t for t in db.query(Team).filter(Team.id.in_(list(wanted) or [0]), Team.archived_at.is_(None))}
    missing = set(wanted) - set(teams)
    if missing:
        raise HTTPException(status_code=400, detail=f"团队不存在或已归档：{sorted(missing)}")
    current = {m.team_id: m for m in db.query(TeamMember).filter(TeamMember.user_id == user.id)}
    changes = {}
    for team_id, member in list(current.items()):
        if team_id not in wanted:
            ensure_owner_remains(db, team_id, user.id, None)
            changes[f"team:{team_id}"] = {"from": TeamRole(member.role).value, "to": None}
            db.delete(member)
    for team_id, role in wanted.items():
        member = current.get(team_id)
        if member is None:
            db.add(TeamMember(team_id=team_id, user_id=user.id, role=role, invited_by=invited_by))
            changes[f"team:{team_id}"] = {"from": None, "to": role.value}
        elif TeamRole(member.role) != role:
            ensure_owner_remains(db, team_id, user.id, role)
            changes[f"team:{team_id}"] = {"from": TeamRole(member.role).value, "to": role.value}
            member.role = role
    return changes


def role_at_least(role, minimum: TeamRole) -> bool:
    return ROLE_RANK[TeamRole(role)] >= ROLE_RANK[minimum]


# ==================== /auth/me ====================

def me_payload(db: Session, principal: Principal) -> dict:
    user = principal.user
    memberships = principal.memberships
    if principal.has(Perm.PLATFORM_TEAMS):  # 团队切换器：platform:teams 列出全部团队
        teams = db.query(Team).filter(Team.archived_at.is_(None)).order_by(Team.created_at, Team.id).all()
    else:
        ids = list(memberships)
        if principal.token_team_id is not None:
            ids = [t for t in ids if t == principal.token_team_id]
        teams = (
            db.query(Team).filter(Team.id.in_(ids or [0]), Team.archived_at.is_(None))
            .order_by(Team.created_at, Team.id).all()
        )
    status = getattr(user.status, "value", user.status)
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "status": status,
        "is_active": status == "active",
        "is_superuser": principal.is_superuser,
        "must_change_password": bool(user.must_change_password),
        "last_login_at": user.last_login_at,
        "password_changed_at": user.password_changed_at,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
        "auth": {"actor_type": principal.actor_type, "token_id": principal.token_id},
        "platform_permissions": sorted(principal.platform_permissions()),
        "teams": [
            {
                "id": t.id,
                "name": t.name,
                "slug": t.slug,
                "role": memberships[t.id].value if t.id in memberships else None,
                "permissions": sorted(principal.permissions(t.id)),
            }
            for t in teams
        ],
    }


def permission_catalog() -> dict:
    return {
        "permissions": [{"code": c, "label": PERMISSION_LABELS.get(c, c), "platform": c in PLATFORM_PERMISSIONS}
                        for c in sorted(PERMISSION_LABELS)],
        "roles": {r.value: sorted(p) for r, p in ROLE_PERMISSIONS.items()},
    }

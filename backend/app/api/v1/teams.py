"""
团队与成员（V3 P1）

- GET /teams：只返回我所在的团队；平台管理员看全部（include_archived=true 时含已归档）。
- POST /teams：平台管理员（platform:teams）。创建者自动成为 owner。
- PATCH /teams/{id}：team:write（owner）。
- DELETE /teams/{id}：team:write；归档（archived_at），名下还有未删除的项目时拒绝。
- 成员：GET 需要 team:read；POST / PATCH / DELETE 需要 team:members（maintainer 起）。
  约束：团队必须保留至少一个 owner；只有 owner（或平台管理员）能任免 owner——maintainer
  既不能把人设为 owner，也不能修改或移除现有 owner。
"""
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.access import ensure_team_permission
from app.core.audit import AuditContext, audit_action, diff_changes, get_audit
from app.core.database import get_db
from app.core.dependencies import get_principal, require
from app.core.permissions import Perm, Principal, TeamRole, authorize, requires, AUTHENTICATED
from app.core.time_utils import cn_now
from app.models import Project, ProjectStatus, Team, TeamMember, User, UserStatus, slugify
from app.services.account_service import ensure_owner_remains, owner_count, permission_catalog

router = APIRouter(prefix="/teams", tags=["团队"])


class TeamResponse(BaseModel):
    id: int
    name: str
    slug: Optional[str] = None
    description: Optional[str] = None
    created_at: Optional[datetime] = None
    archived_at: Optional[datetime] = None
    my_role: Optional[str] = None
    permissions: List[str] = []
    member_count: int = 0


class TeamCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = None
    owner_id: Optional[int] = None    # 不填时创建者本人为 owner


class TeamUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    slug: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = None


class MemberAdd(BaseModel):
    user_id: int
    role: TeamRole = TeamRole.DEVELOPER


class MemberUpdate(BaseModel):
    role: TeamRole


def _team_out(db: Session, principal: Principal, team: Team) -> TeamResponse:
    role = principal.memberships.get(team.id)
    return TeamResponse(
        id=team.id, name=team.name, slug=team.slug, description=team.description,
        created_at=team.created_at, archived_at=team.archived_at,
        my_role=role.value if role else None,
        permissions=sorted(principal.permissions(team.id)),
        member_count=db.query(TeamMember).filter(TeamMember.team_id == team.id).count(),
    )


def _unique_slug(db: Session, wanted: Optional[str], name: str, exclude_id: Optional[int] = None) -> str:
    if wanted:
        slug = slugify(wanted)
        if not slug:
            raise HTTPException(status_code=400, detail="slug 只能包含字母、数字与连字符")
        q = db.query(Team.id).filter(Team.slug == slug)
        if exclude_id:
            q = q.filter(Team.id != exclude_id)
        if q.first():
            raise HTTPException(status_code=400, detail="slug 已被使用")
        return slug
    base = slugify(name) or "team"
    slug, n = base, 1
    while db.query(Team.id).filter(Team.slug == slug, Team.id != (exclude_id or 0)).first():
        n += 1
        slug = f"{base}-{n}"
    return slug


def _member_out(m: TeamMember) -> dict:
    return {
        "id": m.id,
        "team_id": m.team_id,
        "user_id": m.user_id,
        "username": m.user.username if m.user else None,
        "full_name": m.user.full_name if m.user else None,
        "email": m.user.email if m.user else None,
        "user_status": getattr(m.user.status, "value", m.user.status) if m.user else None,
        "role": TeamRole(m.role).value,
        "invited_by": m.invited_by,
        "joined_at": m.joined_at,
    }


def _can_manage_owner(principal: Principal, team_id: int) -> bool:
    """任免 owner：团队 owner，或平台级团队管理（platform:teams）"""
    return principal.has(Perm.PLATFORM_TEAMS) or principal.memberships.get(team_id) == TeamRole.OWNER


# ==================== 团队 ====================

@router.get("", response_model=List[TeamResponse])
@requires(Perm.TEAM_READ, Perm.PLATFORM_TEAMS)
async def list_teams(
    include_archived: bool = False,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """我所在的团队（platform:teams：全部团队，include_archived=true 时含已归档）"""
    q = db.query(Team)
    see_all = principal.has(Perm.PLATFORM_TEAMS)
    if not see_all:
        ids = [tid for tid in principal.memberships if principal.has(Perm.TEAM_READ, tid)]
        q = q.filter(Team.id.in_(ids or [0]))
    if not (include_archived and see_all):
        q = q.filter(Team.archived_at.is_(None))
    return [_team_out(db, principal, t) for t in q.order_by(Team.created_at.asc(), Team.id.asc()).all()]


@router.get("/roles")
@requires(AUTHENTICATED)
async def list_team_roles(principal: Principal = Depends(get_principal)):
    """团队角色预设与权限码说明"""
    return permission_catalog()


@router.post("", response_model=TeamResponse, status_code=201)
@audit_action("team.create", "team")
@requires(Perm.PLATFORM_TEAMS)
async def create_team(
    body: TeamCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.PLATFORM_TEAMS)),
    audit: AuditContext = Depends(get_audit),
):
    if db.query(Team.id).filter(Team.name == body.name).first():
        raise HTTPException(status_code=400, detail="团队名称已存在")
    owner_id = body.owner_id or principal.user.id
    owner = db.query(User).filter(User.id == owner_id).first()
    if owner is None or owner.status != UserStatus.ACTIVE:
        raise HTTPException(status_code=400, detail="owner 用户不存在或未启用")
    team = Team(name=body.name, slug=_unique_slug(db, body.slug, body.name), description=body.description,
                created_by=principal.user.id)
    db.add(team)
    db.flush()
    db.add(TeamMember(team_id=team.id, user_id=owner.id, role=TeamRole.OWNER, invited_by=principal.user.id))
    audit.log(resource=team, team_id=team.id,
              changes={"name": {"from": None, "to": team.name}, "owner_id": {"from": None, "to": owner.id}})
    db.commit()
    db.refresh(team)
    principal._memberships = None
    return _team_out(db, principal, team)


def _get_team(db: Session, principal: Principal, team_id: int, perm: str) -> Team:
    return ensure_team_permission(db, principal, team_id, perm)


@router.get("/{team_id}", response_model=TeamResponse)
@requires(Perm.TEAM_READ)
async def get_team(
    team_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    return _team_out(db, principal, _get_team(db, principal, team_id, Perm.TEAM_READ))


@router.patch("/{team_id}", response_model=TeamResponse)
@audit_action("team.update", "team")
@requires(Perm.TEAM_WRITE)
async def update_team(
    team_id: int,
    body: TeamUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    team = _get_team(db, principal, team_id, Perm.TEAM_WRITE)
    data = body.model_dump(exclude_unset=True)
    if data.get("name") and data["name"] != team.name:
        if db.query(Team.id).filter(Team.name == data["name"], Team.id != team.id).first():
            raise HTTPException(status_code=400, detail="团队名称已存在")
    if "slug" in data:
        data["slug"] = _unique_slug(db, data["slug"], data.get("name") or team.name, exclude_id=team.id)
    changes = diff_changes(team, data)
    for k, v in data.items():
        setattr(team, k, v)
    audit.log(resource=team, team_id=team.id, changes=changes)
    db.commit()
    db.refresh(team)
    return _team_out(db, principal, team)


@router.delete("/{team_id}")
@audit_action("team.archive", "team")
@requires(Perm.TEAM_WRITE)
async def archive_team(
    team_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """归档团队（不物理删除）。名下还有未删除的项目时拒绝。"""
    team = _get_team(db, principal, team_id, Perm.TEAM_WRITE)
    remaining = db.query(Project).filter(Project.team_id == team.id,
                                         Project.status != ProjectStatus.DELETED).count()
    if remaining:
        raise HTTPException(status_code=409, detail=f"团队下还有 {remaining} 个项目，请先删除或移交后再归档")
    team.archived_at = cn_now()
    audit.log(resource=team, team_id=team.id, changes={"archived_at": {"from": None, "to": team.archived_at}})
    db.commit()
    return {"message": "团队已归档", "id": team.id}


# ==================== 成员 ====================

@router.get("/{team_id}/members")
@requires(Perm.TEAM_READ)
async def list_members(
    team_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    _get_team(db, principal, team_id, Perm.TEAM_READ)
    members = (
        db.query(TeamMember).filter(TeamMember.team_id == team_id)
        .order_by(TeamMember.joined_at.asc(), TeamMember.id.asc()).all()
    )
    return [_member_out(m) for m in members]


@router.post("/{team_id}/members", status_code=201)
@audit_action("team.member.add", "team_member")
@requires(Perm.TEAM_MEMBERS, Perm.TEAM_WRITE, Perm.PLATFORM_TEAMS)
async def add_member(
    team_id: int,
    body: MemberAdd,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    team = _get_team(db, principal, team_id, Perm.TEAM_MEMBERS)
    if body.role == TeamRole.OWNER and not _can_manage_owner(principal, team.id):
        authorize(principal, Perm.TEAM_WRITE, team.id)
    user = db.query(User).filter(User.id == body.user_id).first()
    if user is None or user.status == UserStatus.PENDING:
        raise HTTPException(status_code=400, detail="用户不存在或待审批")
    if db.query(TeamMember.id).filter(TeamMember.team_id == team.id, TeamMember.user_id == user.id).first():
        raise HTTPException(status_code=409, detail="该用户已是团队成员")
    member = TeamMember(team_id=team.id, user_id=user.id, role=body.role, invited_by=principal.user.id)
    db.add(member)
    db.flush()
    audit.log(resource_type="team_member", resource_id=member.id, resource_name=user.username, team_id=team.id,
              changes={"user_id": user.id, "role": {"from": None, "to": body.role.value}})
    db.commit()
    db.refresh(member)
    return _member_out(member)


def _get_member(db: Session, team_id: int, user_id: int) -> TeamMember:
    m = db.query(TeamMember).filter(TeamMember.team_id == team_id, TeamMember.user_id == user_id).first()
    if m is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    return m


@router.patch("/{team_id}/members/{user_id}")
@audit_action("team.member.update", "team_member")
@requires(Perm.TEAM_MEMBERS, Perm.TEAM_WRITE, Perm.PLATFORM_TEAMS)
async def update_member(
    team_id: int,
    user_id: int,
    body: MemberUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    team = _get_team(db, principal, team_id, Perm.TEAM_MEMBERS)
    member = _get_member(db, team.id, user_id)
    old = TeamRole(member.role)
    if (old == TeamRole.OWNER or body.role == TeamRole.OWNER) and not _can_manage_owner(principal, team.id):
        # maintainer 不能任免 owner
        authorize(principal, Perm.TEAM_WRITE, team.id)
    ensure_owner_remains(db, team.id, user_id, body.role)
    member.role = body.role
    audit.log(resource_type="team_member", resource_id=member.id,
              resource_name=member.user.username if member.user else None, team_id=team.id,
              changes={"role": {"from": old.value, "to": body.role.value}, "user_id": user_id})
    db.commit()
    db.refresh(member)
    return _member_out(member)


@router.delete("/{team_id}/members/{user_id}")
@audit_action("team.member.remove", "team_member")
@requires(Perm.TEAM_MEMBERS, Perm.TEAM_WRITE, Perm.PLATFORM_TEAMS)
async def remove_member(
    team_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    team = _get_team(db, principal, team_id, Perm.TEAM_MEMBERS)
    member = _get_member(db, team.id, user_id)
    old = TeamRole(member.role)
    if old == TeamRole.OWNER and not _can_manage_owner(principal, team.id):
        authorize(principal, Perm.TEAM_WRITE, team.id)
    ensure_owner_remains(db, team.id, user_id, None)
    audit.log(resource_type="team_member", resource_id=member.id,
              resource_name=member.user.username if member.user else None, team_id=team.id,
              changes={"role": {"from": old.value, "to": None}, "user_id": user_id})
    db.delete(member)
    db.commit()
    return {"message": "已移出团队", "team_id": team.id, "user_id": user_id, "owners_left": owner_count(db, team.id)}

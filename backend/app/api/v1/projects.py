from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.core.audit import AuditContext, audit_action, diff_changes, get_audit
from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.permissions import Perm, Principal
from app.models import Project, ProjectStatus
from app.schemas.project import ProjectCreate, ProjectUpdate, ProjectInDB
from app.core.access import ensure_team_permission, get_project_for_user, scope_projects

router = APIRouter(prefix="/projects", tags=["projects"])


def _check_git_url(url: str):
    from app.services.git_service import validate_git_url
    try:
        validate_git_url(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("")
def list_projects(
    skip: int = 0,
    limit: int = 20,
    team_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal)
):
    """获取项目列表(带分页，排除已删除项目；team_id 筛选某个团队)"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    query = db.query(Project).filter(Project.status != ProjectStatus.DELETED)
    query = scope_projects(query, db, current_user, Perm.PROJECT_READ)
    if team_id:
        query = query.filter(Project.team_id == team_id)
    total = query.count()
    projects = (
        query.order_by(Project.created_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return {
        "total": total,
        "items": projects,
        "skip": skip,
        "limit": limit
    }


@router.post("", response_model=ProjectInDB, status_code=status.HTTP_201_CREATED)
@audit_action("project.create", "project")
def create_project(
    project_data: ProjectCreate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    # 调用者必须在所选团队有 project:write（maintainer 起；平台管理员不限）
    ensure_team_permission(db, current_user, project_data.team_id, Perm.PROJECT_WRITE)
    if project_data.git_url:
        _check_git_url(project_data.git_url)
    new_project = Project(**project_data.model_dump())
    db.add(new_project)
    db.flush()
    audit.log(resource=new_project, changes={k: {"from": None, "to": v}
                                             for k, v in project_data.model_dump().items() if v is not None})
    db.commit()
    db.refresh(new_project)
    return new_project


@router.get("/{project_id}", response_model=ProjectInDB)
def get_project(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal)
):
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_READ)
    return project


@router.put("/{project_id}", response_model=ProjectInDB)
@audit_action("project.update", "project")
def update_project(
    project_id: int,
    project_data: ProjectUpdate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_WRITE)

    update_data = project_data.model_dump(exclude_unset=True)
    if update_data.get("git_url"):
        _check_git_url(update_data["git_url"])
    if update_data.get("status") == ProjectStatus.DELETED.value:
        # 改为"已删除"等同于删除，需要 project:delete
        get_project_for_user(db, current_user, project_id, Perm.PROJECT_DELETE)
    changes = diff_changes(project, update_data)
    for key, value in update_data.items():
        setattr(project, key, value)
    audit.log(resource=project, changes=changes)
    db.commit()
    db.refresh(project)
    return project


@router.delete("/{project_id}")
@audit_action("project.delete", "project")
def delete_project(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_DELETE)

    old_status = project.status
    project.status = ProjectStatus.DELETED
    audit.log(resource=project, changes={"status": {"from": getattr(old_status, "value", old_status),
                                                    "to": "deleted"}})
    db.commit()
    return {"message": "删除成功", "id": project_id}

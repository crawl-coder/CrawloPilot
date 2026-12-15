from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.core.audit import AuditContext, audit_action, diff_changes, get_audit
from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.permissions import Perm, Principal, requires
from app.models import Project, ProjectStatus
from app.schemas.project import ProjectCreate, ProjectUpdate, ProjectInDB
from app.core.access import ensure_team_permission, get_project_for_user, scope_projects

router = APIRouter(prefix="/projects", tags=["projects"])

SOURCE_TYPES = ("git", "upload")


def _check_git_url(url: str):
    from app.services.git_service import validate_git_url
    try:
        validate_git_url(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _check_source_type(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = str(value).strip().lower()
    if value not in SOURCE_TYPES:
        raise HTTPException(status_code=400, detail="source_type 只能是 git 或 upload")
    return value


def _check_git_ref(ref: Optional[str]) -> Optional[str]:
    if ref is None:
        return None
    from app.services.git_mirror import validate_ref
    try:
        return validate_ref(ref)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _check_subdir(subdir: Optional[str]) -> Optional[str]:
    if subdir is None:
        return None
    from app.services.git_mirror import validate_subdir
    try:
        value = validate_subdir(subdir)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return value or None


def _check_git_credential(db: Session, cred_id: Optional[int], *, actor=None,
                          team_id: Optional[int] = None, git_url: Optional[str] = None):
    if not cred_id:
        return
    from app.models import GitCredential
    from app.services.credential_service import CredentialError, validate_credential_reference
    cred = db.query(GitCredential).filter(
        GitCredential.id == cred_id,
        GitCredential.is_active == True,  # noqa: E712
    ).first()
    if not cred:
        raise HTTPException(status_code=400, detail="所选 Git 凭据不存在或已停用")
    try:
        validate_credential_reference(db, actor, cred, project_team_id=team_id, git_url=git_url)
    except CredentialError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


def _validate_source_fields(db: Session, data: dict, existing: Optional[Project] = None, *, actor=None):
    if "git_url" in data and data.get("git_url"):
        _check_git_url(data["git_url"])
    if "git_ref" in data:
        if data["git_ref"] is None:
            data["git_ref"] = "main"
        else:
            data["git_ref"] = _check_git_ref(data["git_ref"])
    if "git_credential_id" in data and data["git_credential_id"]:
        _check_git_credential(
            db, data["git_credential_id"], actor=actor,
            team_id=data.get("team_id", getattr(existing, "team_id", None)),
            git_url=data.get("git_url", getattr(existing, "git_url", None)),
        )
    if "subdir" in data and data["subdir"] is not None:
        data["subdir"] = _check_subdir(data["subdir"])
    if "source_type" in data:
        data["source_type"] = _check_source_type(data["source_type"])
        if data["source_type"] is None:
            data.pop("source_type")
    if "source_type" not in data:
        if existing is None:
            data["source_type"] = "git" if data.get("git_url") else "upload"
        elif data.get("git_url") and (existing.source_type or "upload") == "upload":
            # 给上传型项目补 Git 地址：视为配置 Git 代码源
            data["source_type"] = "git"
    final_source = data.get("source_type", getattr(existing, "source_type", None) or "upload")
    final_url = data.get("git_url", getattr(existing, "git_url", None))
    if final_source == "git" and not final_url:
        raise HTTPException(status_code=400, detail="Git 代码源必须配置 git_url")
    if existing is None and not data.get("git_ref"):
        data["git_ref"] = "main"


def _validate_project_params(data: dict) -> None:
    """项目默认参数（V3 P3/P4）：default_settings / default_env 合法键值映射；runtime 合法运行环境。"""
    from app.services.runtime_config import RuntimeConfigError, normalize_runtime
    if "runtime" in data:
        try:
            data["runtime"] = normalize_runtime(data["runtime"])
        except RuntimeConfigError as e:
            raise HTTPException(status_code=422, detail=str(e))
    if "default_settings" not in data and "default_env" not in data:
        return
    from app.services.run_service import RunCreateError, check_params
    try:
        settings, _, env = check_params(
            data.get("default_settings") if "default_settings" in data else None,
            None,
            data.get("default_env") if "default_env" in data else None,
        )
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    if "default_settings" in data:
        data["default_settings"] = settings
    if "default_env" in data:
        data["default_env"] = env


@router.get("")
@requires(Perm.PROJECT_READ)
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
@requires(Perm.PROJECT_WRITE)
def create_project(
    project_data: ProjectCreate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    # 调用者必须在所选团队有 project:write（maintainer 起；平台管理员不限）
    ensure_team_permission(db, current_user, project_data.team_id, Perm.PROJECT_WRITE)
    data = project_data.model_dump()
    _validate_project_params(data)
    _validate_source_fields(db, data, actor=current_user)
    new_project = Project(**data)
    db.add(new_project)
    db.flush()
    audit.log(resource=new_project, changes={k: {"from": None, "to": v}
                                             for k, v in data.items() if v is not None})
    db.commit()
    db.refresh(new_project)
    return new_project


@router.get("/{project_id}", response_model=ProjectInDB)
@requires(Perm.PROJECT_READ)
def get_project(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal)
):
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_READ)
    return project


@router.put("/{project_id}", response_model=ProjectInDB)
@router.patch("/{project_id}", response_model=ProjectInDB)
@audit_action("project.update", "project")
@requires(Perm.PROJECT_WRITE, Perm.PROJECT_DELETE)
def update_project(
    project_id: int,
    project_data: ProjectUpdate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_WRITE)

    update_data = project_data.model_dump(exclude_unset=True)
    _validate_project_params(update_data)
    if update_data.get("status") == ProjectStatus.DELETED.value:
        # 改为"已删除"等同于删除，需要 project:delete
        get_project_for_user(db, current_user, project_id, Perm.PROJECT_DELETE)
    _validate_source_fields(db, update_data, existing=project, actor=current_user)
    if update_data.get("status") is not None:
        update_data["status"] = ProjectStatus(update_data["status"])
    changes = diff_changes(project, update_data)
    for key, value in update_data.items():
        setattr(project, key, value)
    audit.log(resource=project, changes=changes)
    db.commit()
    db.refresh(project)
    return project


@router.delete("/{project_id}")
@audit_action("project.delete", "project")
@requires(Perm.PROJECT_DELETE)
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

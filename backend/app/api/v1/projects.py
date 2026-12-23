from typing import Optional

import anyio.from_thread

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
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
    if existing is None:
        if data.get("git_credential_id"):
            _check_git_credential(db, data["git_credential_id"], actor=actor,
                                  team_id=data.get("team_id"), git_url=data.get("git_url"))
    else:
        # 更新：只要最终生效的 git_url / git_credential_id / source_type 任一变化且最终仍绑定凭据，
        # 就按最终的 git_url、项目团队、调用者重新校验凭据引用（防止只改 git_url 把已绑定凭据外发到别的主机）
        final_cred = data["git_credential_id"] if "git_credential_id" in data else existing.git_credential_id
        changed = any(
            key in data and data[key] != getattr(existing, key, None)
            for key in ("git_url", "git_credential_id", "source_type")
        )
        final_url = data["git_url"] if "git_url" in data else existing.git_url
        # 最终没有 git_url 时凭据无处可发（同步时 resolve_project_credential 仍会按主机拒绝）
        if final_cred and changed and final_url:
            _check_git_credential(db, final_cred, actor=actor, team_id=existing.team_id, git_url=final_url)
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


class ProjectFromTemplate(BaseModel):
    team_id: int
    name: str = Field(min_length=1, max_length=100)
    description: Optional[str] = None
    package: str = Field(min_length=1, max_length=50, description="Python 包名（crawlo startproject 的项目名）")
    spider_name: str = Field(min_length=1, max_length=64, description="示例爬虫名")
    start_url: str = Field(min_length=1, max_length=2048, description="示例爬虫的起始 URL")
    publish: bool = Field(True, description="生成后自动发布为当前版本（同步出示例爬虫）")
    runtime: Optional[dict] = None


@router.post("/from-template", status_code=status.HTTP_201_CREATED)
@audit_action("project.create", "project")
@requires(Perm.PROJECT_WRITE, Perm.CODE_WRITE)
def create_project_from_template(
    body: ProjectFromTemplate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """从内置模板创建项目（3.0.x）：最小 Crawlo 项目（同 crawlo startproject <包名> minimal + 示例爬虫），
    渲染后作为项目第 1 个版本（source=template，不执行用户代码）；publish=true 时自动发布并同步爬虫。
    需要所选团队的 project:write 与 code:write。"""
    from app.services import project_template
    from app.services.project_revisions import publish_revision, revision_detail

    ensure_team_permission(db, current_user, body.team_id, Perm.PROJECT_WRITE)
    ensure_team_permission(db, current_user, body.team_id, Perm.CODE_WRITE)
    try:
        ctx = project_template.template_context(body.package, body.spider_name, body.start_url)
    except project_template.TemplateError as e:
        raise HTTPException(status_code=422, detail=str(e))
    data = {"team_id": body.team_id, "name": body.name.strip(), "description": body.description,
            "source_type": "upload"}
    if body.runtime is not None:
        data["runtime"] = body.runtime
    _validate_project_params(data)
    _validate_source_fields(db, data, actor=current_user)
    project = Project(**data)
    db.add(project)
    db.flush()
    audit.log(resource=project, detail=(f"template={project_template.TEMPLATE_NAME} package={ctx['package']} "
                                        f"spider={ctx['spider_name']} publish={body.publish}"),
              changes={k: {"from": None, "to": v} for k, v in data.items() if v is not None})
    db.commit()
    db.refresh(project)
    rev, _ = project_template.create_template_revision(
        db, project, ctx, created_by=getattr(current_user, "id", None), actor=current_user)
    published = None
    if body.publish and rev.status == "ready":
        published = publish_revision(db, project, rev, actor=current_user)
    db.refresh(project)
    return {
        "project": ProjectInDB.model_validate(project).model_dump(mode="json"),
        "revision": revision_detail(rev, project.current_revision_id),
        "published": published is not None,
        "spiders": [s.get("name") for s in (rev.spiders or []) if isinstance(s, dict)],
        "template": project_template.TEMPLATE_NAME,
    }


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
    if update_data.get("status") == ProjectStatus.DELETED:
        # 改为"已删除"与 DELETE 同语义：级联停用调度 / 取消排队 / 停止运行中
        update_data.pop("status")
        changes = diff_changes(project, update_data)
        for key, value in update_data.items():
            setattr(project, key, value)
        _delete_project_cascade(db, project, audit, extra_changes=changes)
        db.refresh(project)
        return project
    changes = diff_changes(project, update_data)
    for key, value in update_data.items():
        setattr(project, key, value)
    audit.log(resource=project, changes=changes)
    db.commit()
    db.refresh(project)
    return project


def _cascade_project_delete(db: Session, project: Project) -> dict:
    """删除项目的同一事务内级联（不提交）：
    - 停用项目下所有启用中的调度（enabled=False，清空 next_fire_at / next_run_time）；
    - 排队中（PENDING）的运行经 run_state.transition 转 CANCELLED；
    - Agent v1 运行中（RUNNING / PAUSED）的运行转 STOPPING（desired_state=stop），由 Agent 终止进程后回报；
    - 旧执行器运行中的运行返回 id 列表，由调用方在提交后经停止服务处理。
    返回统计（写入审计 changes）。"""
    from sqlalchemy import or_
    from app.models import Schedule, Spider, TaskInstance, TaskStatus
    from app.services import run_state

    disabled = []
    for sched in (db.query(Schedule)
                  .filter(Schedule.project_id == project.id, Schedule.enabled == True,  # noqa: E712
                          Schedule.deleted_at.is_(None)).all()):
        sched.enabled = False
        sched.next_fire_at = None
        sched.next_run_time = None
        disabled.append(sched.id)
    db.flush()

    spider_ids = db.query(Spider.id).filter(Spider.project_id == project.id)
    runs = (db.query(TaskInstance.id, TaskInstance.status, TaskInstance.deploy_mode)
            .filter(or_(TaskInstance.project_id == project.id, TaskInstance.spider_id.in_(spider_ids)),
                    TaskInstance.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED]))
            .order_by(TaskInstance.id).all())
    cancelled, stopping, legacy_running, failed = [], [], [], {}
    for run_id, run_status, deploy_mode in runs:
        run_status = run_status if isinstance(run_status, TaskStatus) else TaskStatus(run_status)
        mode = getattr(deploy_mode, "value", deploy_mode) or "local"
        try:
            if run_status == TaskStatus.PENDING:
                if run_state.transition(db, run_id, {TaskStatus.PENDING}, TaskStatus.CANCELLED, commit=False,
                                        desired_state="stop", finish_reason="project_deleted",
                                        error_message="项目已删除，排队中的运行已取消"):
                    cancelled.append(run_id)
            elif mode == "agent":
                if run_state.transition(db, run_id, {TaskStatus.RUNNING, TaskStatus.PAUSED}, TaskStatus.STOPPING,
                                        commit=False, event={"reason": "project_deleted"}):
                    stopping.append(run_id)
            else:
                legacy_running.append(run_id)
        except Exception as e:  # noqa: BLE001  单个运行失败不阻止删除
            failed[str(run_id)] = str(e)[:200]
    return {"disabled_schedules": disabled, "cancelled_runs": cancelled, "stopping_runs": stopping,
            "legacy_running": legacy_running, "stop_failed": failed}


def _stop_legacy_runs(db: Session, run_ids, failed: dict) -> list:
    """旧执行器运行中的运行：走现有停止服务（找不到句柄等失败只记录，不阻止删除）。

    在线程池里调用（路由是普通 def）；停止服务是 async（旧执行器的 stop_task），用
    anyio.from_thread.run 回到事件循环执行，本线程等待其结束——会话仍是顺序使用，不会被并发访问。"""
    from app.models import TaskInstance
    from app.services.task_service import TaskStopError, stop_task_instance
    stopped = []
    for run_id in run_ids:
        task = db.get(TaskInstance, run_id)
        if task is None:
            continue
        try:
            anyio.from_thread.run(stop_task_instance, db, task)
            stopped.append(run_id)
        except TaskStopError as e:
            failed[str(run_id)] = str(e)[:200]
        except Exception as e:  # noqa: BLE001
            db.rollback()
            failed[str(run_id)] = f"停止失败: {e}"[:200]
    return stopped


def _delete_project_cascade(db: Session, project: Project, audit: AuditContext,
                            extra_changes: Optional[dict] = None) -> dict:
    """删除级联（批量改调度 / 运行状态，可能较慢）：同步执行，调用方路由是普通 def（线程池）"""
    old_status = project.status
    project.status = ProjectStatus.DELETED
    stats = _cascade_project_delete(db, project)
    db.commit()  # 项目状态 + 调度停用 + 排队取消 + Agent 运行 STOPPING 同一事务提交
    legacy = stats.pop("legacy_running")
    stats["legacy_stopped"] = _stop_legacy_runs(db, legacy, stats["stop_failed"]) if legacy else []
    changes = dict(extra_changes or {})
    changes["status"] = {"from": getattr(old_status, "value", old_status), "to": "deleted"}
    changes["cascade"] = {"from": None, "to": stats}
    audit.log(resource=project, changes=changes)
    db.commit()
    return stats


@router.delete("/{project_id}")
@audit_action("project.delete", "project")
@requires(Perm.PROJECT_DELETE)
def delete_project(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """删除项目（软删除）：同时停用调度、取消排队运行、停止运行中的运行（停止失败不阻止删除，记入审计）"""
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_DELETE)
    stats = _delete_project_cascade(db, project, audit)
    return {"message": "删除成功", "id": project_id, **stats}

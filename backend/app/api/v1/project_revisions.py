"""项目代码版本 API（V3 P3，计划 4.2 / 6.2）：上传、同步、发布 / 回滚、只读浏览、爬虫发现。"""
from typing import Optional

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.access import get_project_for_user
from app.core.audit import AuditContext, audit_action, get_audit
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.permissions import Perm, Principal, requires
from app.models import CodeRevision, ProjectJob, RevisionEvent
from app.services import project_jobs
from app.services import project_revisions as revisions_svc
from app.services.git_mirror import validate_ref
from app.services.project_revisions import (
    browse_content, browse_tree, create_revision_from_upload, discover_project,
    event_item, publish_revision, revision_detail, revision_item,
)

router = APIRouter(prefix="/projects", tags=["项目代码版本"])


class SyncIn(BaseModel):
    ref: Optional[str] = None


class PublishIn(BaseModel):
    action: Optional[str] = None


class DiscoverIn(BaseModel):
    revision_id: Optional[int] = None


def _get_revision(db: Session, project_id: int, revision_id: int) -> CodeRevision:
    rev = (db.query(CodeRevision)
           .filter(CodeRevision.id == int(revision_id), CodeRevision.project_id == project_id).first())
    if rev is None:
        raise HTTPException(status_code=404, detail="代码版本不存在")
    return rev


# ==================== 上传 / 同步 / 作业 ====================

@router.post("/{project_id}/revisions", status_code=status.HTTP_201_CREATED)
@audit_action("code.upload", "project")
@requires(Perm.CODE_WRITE)
def upload_project_revision(
    project_id: int,
    request: Request,
    file: UploadFile = File(...),
    message: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """上传代码包（zip / tar / tar.gz / tgz / tar.bz2），生成项目新版本（source=upload）。

    普通 def：multipart 由框架异步读取落盘后，整个处理（解压 / 打包 / 静态发现 / 写库）在线程池里执行，
    期间事件循环照常处理其他请求。"""
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_WRITE)
    audit.set_team(project.team_id)
    filename = file.filename or ""
    if not message:
        message = request.query_params.get("message")
    rev, created = create_revision_from_upload(
        db, project, file, filename, message=message,
        created_by=getattr(current_user, "id", None), actor=current_user,
    )
    audit.log(resource=project, detail=f"file={filename[:128]} revision={rev.id} digest={rev.digest[:12]}")
    db.commit()
    db.refresh(project)
    detail = revision_detail(rev, project.current_revision_id)
    # 顶层字段即版本详情（含版本自己的 message）；不要用提示文案覆盖 message
    return {**detail, "revision": detail, "created": created}


@router.post("/{project_id}/sync", status_code=status.HTTP_202_ACCEPTED)
@audit_action("code.sync", "project")
@requires(Perm.CODE_WRITE)
def sync_project(
    project_id: int,
    body: Optional[SyncIn] = Body(None),
    ref: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """后台同步项目 Git 仓库（fetch → archive → 生成版本）。body / query 可带 ref 覆盖 git_ref。"""
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_WRITE)
    audit.set_team(project.team_id)
    if (project.source_type or "upload") != "git" or not project.git_url:
        raise HTTPException(status_code=400, detail="项目不是 Git 代码源或未配置 Git 仓库地址")
    target_ref = (body.ref if body and body.ref else ref) or None
    if target_ref is not None:
        try:
            target_ref = validate_ref(target_ref)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    job = project_jobs.create_job(db, project, "sync", {"ref": target_ref}, getattr(current_user, "id", None))
    audit.log(resource=project, detail=f"job={job.id} ref={target_ref or project.git_ref}")
    db.commit()
    db.refresh(job)
    job_id = job.id
    data = project_jobs.job_out(job, with_log=True)
    project_jobs.start_job(job_id)
    return data


@router.get("/{project_id}/jobs")
@requires(Perm.CODE_READ)
def list_project_jobs(
    project_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    limit = max(1, min(int(limit or 20), 100))
    jobs = (db.query(ProjectJob).filter(ProjectJob.project_id == project_id)
            .order_by(ProjectJob.id.desc()).limit(limit).all())
    return {"total": len(jobs), "items": [project_jobs.job_out(j, with_log=True) for j in jobs]}


@router.get("/{project_id}/jobs/{job_id}")
@requires(Perm.CODE_READ)
def get_project_job(
    project_id: int,
    job_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    job = (db.query(ProjectJob)
           .filter(ProjectJob.id == job_id, ProjectJob.project_id == project_id).first())
    if job is None:
        raise HTTPException(status_code=404, detail="作业不存在")
    return project_jobs.job_out(job, with_log=True)


# ==================== 版本列表 / 详情 ====================

@router.get("/{project_id}/revisions")
@requires(Perm.CODE_READ)
def list_project_revisions(
    project_id: int,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    from app.core.pagination import clamp_pagination
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    query = db.query(CodeRevision).filter(CodeRevision.project_id == project.id)
    total = query.count()
    rows = query.order_by(CodeRevision.seq.desc(), CodeRevision.id.desc()).offset(skip).limit(limit).all()
    return {
        "total": total,
        "items": [revision_item(r, project.current_revision_id) for r in rows],
        "skip": skip,
        "limit": limit,
        "current_revision_id": project.current_revision_id,
    }


@router.get("/{project_id}/revisions/{revision_id}")
@requires(Perm.CODE_READ)
def get_project_revision(
    project_id: int,
    revision_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    rev = _get_revision(db, project.id, revision_id)
    data = revision_detail(rev, project.current_revision_id)
    events = (db.query(RevisionEvent)
              .filter(RevisionEvent.project_id == project.id,
                      RevisionEvent.to_revision_id == rev.id)
              .order_by(RevisionEvent.id.desc()).limit(50).all())
    data["events"] = [event_item(e) for e in events]
    return data


@router.get("/{project_id}/revisions/{revision_id}/events")
@requires(Perm.CODE_READ)
def list_revision_events(
    project_id: int,
    revision_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    rev = _get_revision(db, project.id, revision_id)
    events = (db.query(RevisionEvent)
              .filter(RevisionEvent.project_id == project.id,
                      RevisionEvent.to_revision_id == rev.id)
              .order_by(RevisionEvent.id).all())
    return {"total": len(events), "items": [event_item(e) for e in events]}


# ==================== 发布 / 回滚 ====================

@router.post("/{project_id}/revisions/{revision_id}/publish")
@audit_action("code.publish", "project")
@requires(Perm.PROJECT_WRITE)
def publish_project_revision(
    project_id: int,
    revision_id: int,
    body: Optional[PublishIn] = Body(None),
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """把某版本设为项目当前版本（指回旧版本即回滚）；同步 spider 表并写 revision_event。

    发布 / 回滚直接改变线上运行的代码，要求 project:write（maintainer 及以上）；
    上传 / 同步 / 发现只要 code:write（developer 也可以）。"""
    project = get_project_for_user(db, current_user, project_id, Perm.PROJECT_WRITE)
    audit.set_team(project.team_id)
    rev = _get_revision(db, project.id, revision_id)
    action = body.action if body and body.action in ("publish", "rollback") else None
    try:
        result = publish_revision(db, project, rev, actor=current_user, action=action)
    except revisions_svc.revisions.RevisionUnavailable as e:
        raise HTTPException(status_code=410, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit.log(resource=project, detail=f"revision={rev.id} action={result['action']}")
    db.commit()
    result["message"] = "回滚成功" if result["action"] == "rollback" else "发布成功"
    return result


# ==================== 爬虫发现 ====================

@router.post("/{project_id}/discover")
@audit_action("code.discover", "project")
@requires(Perm.CODE_WRITE)
def discover_project_spiders(
    project_id: int,
    body: Optional[DiscoverIn] = Body(None),
    revision_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """静态发现项目当前版本（或指定版本）的爬虫并同步 spider 表。"""
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_WRITE)
    audit.set_team(project.team_id)
    rid = (body.revision_id if body and body.revision_id else revision_id)
    try:
        result = discover_project(db, project, rid)
    except revisions_svc.revisions.RevisionUnavailable as e:
        raise HTTPException(status_code=410, detail=str(e))
    audit.log(resource=project, detail=f"revision={result.get('revision_id')} spiders={result.get('spiders_count')}")
    db.commit()
    return result


# ==================== 只读浏览 ====================

@router.get("/{project_id}/revisions/{revision_id}/tree")
@requires(Perm.CODE_READ)
def get_revision_tree(
    project_id: int,
    revision_id: int,
    path: str = "",
    max_depth: int = 3,
    depth: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    rev = _get_revision(db, project.id, revision_id)
    use_depth = depth if depth is not None else max_depth
    return browse_tree(rev, path=path, max_depth=use_depth)


@router.get("/{project_id}/revisions/{revision_id}/content")
@requires(Perm.CODE_READ)
def get_revision_content(
    project_id: int,
    revision_id: int,
    path: str = Query(...),
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
):
    project = get_project_for_user(db, current_user, project_id, Perm.CODE_READ)
    rev = _get_revision(db, project.id, revision_id)
    return browse_content(rev, path)

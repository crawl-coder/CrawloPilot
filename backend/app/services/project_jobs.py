"""项目代码后台作业（V3 P3）：sync（Git 镜像同步）/ build（爬虫发现与校验）。

与服务器管理通道作业（server_job）同一模式：路由提交 project_job 行（pending）后立即返回，
由 scheduler / all 角色进程领取执行（services/job_queue.py；api 角色只排队），日志逐行追加（不含任何凭据明文）。
"""
from __future__ import annotations

import logging
from typing import Optional

from app.core.time_utils import cn_now
from app.models import ProjectJob

logger = logging.getLogger(__name__)

JOB_TYPES = ("sync", "build")
JOB_LOG_MAX_CHARS = 20000


class ProjectJobError(RuntimeError):
    pass


class _JobLog:
    def __init__(self, db, job):
        self.db, self.job = db, job

    def __call__(self, line: str) -> None:
        stamp = cn_now().strftime("%H:%M:%S")
        text = (self.job.log or "") + f"[{stamp}] {str(line).rstrip()}\n"
        if len(text) > JOB_LOG_MAX_CHARS:
            text = "...（前面的日志已截断）\n" + text[-JOB_LOG_MAX_CHARS:]
        self.job.log = text
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()


def create_job(db, project, job_type: str, params: Optional[dict], created_by: Optional[int]):
    if job_type not in JOB_TYPES:
        raise ValueError(f"未知的作业类型：{job_type}")
    job = ProjectJob(
        project_id=project.id, type=job_type, status="pending", params=params or {},
        created_by=created_by, created_at=cn_now(),
    )
    db.add(job)
    db.flush()
    return job


def start_job(job_id: int) -> None:
    """提交作业（路由已提交作业行后调用）：api 角色只排队，scheduler / all 角色领取执行（services/job_queue.py）"""
    from app.services import job_queue
    job_queue.submit("project", job_id)


def wait_job(job_id: int, timeout: float = 30) -> bool:
    from app.services import job_queue
    return job_queue.wait("project", job_id, timeout)


def run_job(job_id: int) -> None:
    """同步领取并执行一个作业（条件 UPDATE 领取，已被领取 / 不再 pending 时直接返回）"""
    from app.core.database import SessionLocal
    from app.services import job_queue
    db = SessionLocal()
    try:
        if job_queue.claim(db, "project", job_id):
            execute_claimed(db, job_id)
    finally:
        db.close()


def execute_claimed(db, job_id: int) -> None:
    """执行已领取（status=running）的作业，写最终状态。由 job_queue 在工作线程中调用。"""
    try:
        job = db.get(ProjectJob, job_id)
        if job is None or job.status != "running":
            return
        log = _JobLog(db, job)
        try:
            message = _execute(db, job, log)
            job = db.get(ProjectJob, job_id)
            job.status, job.message = "succeeded", (message or "")[:512]
            log(f"成功：{message}")
        except Exception as e:  # noqa: BLE001  作业线程不应静默崩溃
            db.rollback()
            job = db.get(ProjectJob, job_id)
            job.status, job.message = "failed", str(e)[:500]
            try:
                log(f"失败：{e}")
            except Exception:
                pass
        job = db.get(ProjectJob, job_id)
        job.finished_at = cn_now()
        db.commit()
    except Exception as e:  # pragma: no cover
        logger.exception(f"项目作业 #{job_id} 异常: {e}")
        db.rollback()


def _actor_username(db, user_id):
    if not user_id:
        return None
    from app.models import User
    user = db.get(User, user_id)
    return user.username if user else None


def _execute(db, job, log) -> str:
    from app.models import CodeRevision, Project
    from app.services import code_revision as revisions
    from app.services import project_revisions as pr
    from app.services import spider_discovery
    from app.services.git_mirror import GitSyncError, sync_project_git

    project = db.get(Project, job.project_id)
    if project is None:
        raise ProjectJobError("项目不存在")
    params = job.params or {}
    if job.type == "sync":
        if (project.source_type or "upload") != "git" or not project.git_url:
            raise ProjectJobError("项目不是 Git 代码源或未配置 Git 仓库地址")
        ref = params.get("ref")
        if ref is not None and not str(ref).strip():
            ref = None
        log(f"同步项目 {project.name}（ref={ref or project.git_ref or 'main'}）")
        try:
            result = sync_project_git(
                db, project, ref=ref, created_by=job.created_by,
                actor=_actor_username(db, job.created_by), log=log,
            )
        except GitSyncError as e:
            if getattr(e, "revision_id", None):
                db.rollback()
                job = db.get(ProjectJob, job.id)
                job.revision_id = e.revision_id
                db.commit()
            raise ProjectJobError(str(e))
        rev = result["revision"]
        job = db.get(ProjectJob, job.id)
        job.revision_id = rev.id
        db.commit()
        if result["created"]:
            return f"同步完成：新版本 #{rev.seq}（{rev.digest[:12]}，commit {result['commit'][:12]}）"
        return f"同步完成：内容未变，复用版本 #{rev.seq}（{rev.digest[:12]}，commit {result['commit'][:12]}）"

    if job.type == "build":
        revision_id = params.get("revision_id") or project.current_revision_id
        rev = db.get(CodeRevision, int(revision_id)) if revision_id else None
        if rev is None or rev.project_id != project.id:
            raise ProjectJobError("代码版本不存在")
        path = revisions.ensure_available(rev)
        analysis = spider_discovery.analyze_artifact(path)
        rev.spiders = analysis["spiders"]
        rev.check_result = analysis["check_result"]
        if not rev.python_version:
            rev.python_version = analysis.get("python_version")
        if not rev.crawlo_version:
            rev.crawlo_version = analysis.get("crawlo_version")
        db.commit()
        job = db.get(ProjectJob, job.id)
        job.revision_id = rev.id
        db.commit()
        log(f"发现爬虫 {len(analysis['spiders'])} 个：" + ", ".join(s["name"] for s in analysis["spiders"]))
        if project.current_revision_id == rev.id:
            sync = pr.sync_spiders_for_revision(db, project, rev)
            db.commit()
            log(f"同步 spider 表：新增 {sync['created']}，更新 {sync['updated']}，缺失 {sync['missing']}")
            return f"构建完成：发现 {len(analysis['spiders'])} 个爬虫，缺失 {len(sync['missing'])} 个"
        return f"构建完成：发现 {len(analysis['spiders'])} 个爬虫"
    raise ProjectJobError(f"未知的作业类型：{job.type}")


def job_out(job: ProjectJob, with_log: bool = True) -> dict:
    from app.services.project_revisions import _iso
    data = {
        "id": job.id,
        "project_id": job.project_id,
        "type": job.type,
        "status": job.status,
        "message": job.message,
        "params": job.params,
        "revision_id": job.revision_id,
        "created_by": job.created_by,
        "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at),
        "finished_at": _iso(job.finished_at),
    }
    if with_log:
        data["log"] = job.log or ""
    return data

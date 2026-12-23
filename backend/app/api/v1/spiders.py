"""
爬虫管理 API 路由
"""
from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, UploadFile, File
from sqlalchemy.orm import Session
from typing import List, Optional, Dict
from datetime import datetime
from app.core.time_utils import cn_now
import logging

from app.core.audit import AuditContext, audit_action, diff_changes, get_audit
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.permissions import Perm, Principal, requires
from app.models import User, Spider, Node
from app.schemas.spider import SpiderCreate, SpiderUpdate, SpiderOut
from app.core.access import get_project_for_user, get_spider_for_user, scope_spiders
from app.services.code_dir import existing_spider_code_dir, spider_code_path
import os

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/spiders", tags=["爬虫管理"])


# ==================== Pydantic Schemas ====================

from pydantic import BaseModel


class RunSpiderRequest(BaseModel):
    """运行爬虫请求（V3 P2：与 POST /runs 同一服务；target / settings / spider_args 为新字段）"""
    target: Optional[Dict] = None  # {"server_id": n} | {"labels": {...}} | {"any": true}
    settings: Optional[Dict] = None  # -s KEY=VALUE
    spider_args: Optional[Dict] = None  # -a key=value
    node_id: Optional[int] = None  # 指定目标节点（旧执行器），target 与 node_id 都为空 = 本地运行
    memory_limit: Optional[str] = None  # Docker 内存限制，如 "512m" / "1g"
    cpu_limit: Optional[float] = None   # Docker CPU 配额（核数）
    args: Optional[str] = None          # 命令行参数，如 "-a start_date=2026-08-01"
    env: Optional[Dict[str, str]] = None  # 额外环境变量
    timeout_seconds: Optional[int] = None  # 超时（秒），0 = 不限；未填取爬虫配置或默认值



# ==================== 公共辅助 ====================

def _check_git_url(url: Optional[str]) -> Optional[str]:
    """统一 Git URL 校验（S4）；空值放行"""
    if not url:
        return url
    from app.services.git_service import validate_git_url
    try:
        return validate_git_url(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _check_branch(branch: Optional[str]) -> Optional[str]:
    if not branch:
        return branch
    from app.services.git_service import validate_branch_name
    try:
        return validate_branch_name(branch)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _check_shared_credential(db: Session, current_user: Principal, cred_id: int, *,
                             project_team_id: Optional[int] = None,
                             git_url: Optional[str] = None):
    """Git 凭据引用校验（V3 P3，规则在 credential_service.validate_credential_reference）：
    - platform：仅平台管理员可引用（沿用 P0 规则）
    - team：仅该团队成员（credential:use）可引用，且项目团队一致
    - personal：只有所有者可用
    - host 必须与仓库主机一致；空 host 仅管理员可用"""
    from app.models import GitCredential
    from app.services.credential_service import CredentialError, validate_credential_reference
    cred = db.query(GitCredential).filter(
        GitCredential.id == cred_id,
        GitCredential.is_active == True,  # noqa: E712
    ).first()
    if not cred:
        raise HTTPException(status_code=400, detail="所选 Git 凭据不存在或已停用")
    try:
        validate_credential_reference(db, current_user, cred,
                                      project_team_id=project_team_id, git_url=git_url)
    except CredentialError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return cred


def _validate_spider_params(db: Session, data: dict) -> None:
    """校验 default_args / default_settings / default_env / timeout_seconds / runtime / 断点续爬（V3 P3/P4）。"""
    from app.services.run_service import RunCreateError, check_params
    if "runtime" in data:
        from app.services.runtime_config import RuntimeConfigError, normalize_runtime
        try:
            data["runtime"] = normalize_runtime(data["runtime"])
        except RuntimeConfigError as e:
            raise HTTPException(status_code=422, detail=str(e))
    if "checkpoint_enabled" in data and data["checkpoint_enabled"] is not None:
        if not isinstance(data["checkpoint_enabled"], bool):
            raise HTTPException(status_code=422, detail="checkpoint_enabled 必须是布尔值")
    if "checkpoint_keep_runs" in data and data["checkpoint_keep_runs"] is not None:
        try:
            keep = int(data["checkpoint_keep_runs"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="checkpoint_keep_runs 必须是整数")
        if keep < 1 or keep > 100:
            raise HTTPException(status_code=422, detail="checkpoint_keep_runs 必须在 1..100 之间")
        data["checkpoint_keep_runs"] = keep
    keys = ("default_args", "default_settings", "default_env")
    if any(k in data for k in keys):
        try:
            settings, args, env = check_params(
                data.get("default_settings") if "default_settings" in data else None,
                data.get("default_args") if "default_args" in data else None,
                data.get("default_env") if "default_env" in data else None,
            )
        except RunCreateError as e:
            raise HTTPException(status_code=e.status_code, detail=str(e))
        if "default_settings" in data:
            data["default_settings"] = settings
        if "default_args" in data:
            data["default_args"] = args
        if "default_env" in data:
            data["default_env"] = env
    if "timeout_seconds" in data and data["timeout_seconds"] is not None:
        try:
            timeout = int(data["timeout_seconds"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="timeout_seconds 必须是整数")
        if timeout < 0:
            raise HTTPException(status_code=422, detail="timeout_seconds 不能为负数（0 = 不限）")
        data["timeout_seconds"] = timeout
    if "retry_policy" in data:
        from app.services.schedule_engine import RetryPolicyError, normalize_retry_policy
        try:
            data["retry_policy"] = normalize_retry_policy(data["retry_policy"])
        except RetryPolicyError as e:
            raise HTTPException(status_code=422, detail=str(e))


# ==================== 爬虫管理 ====================

@router.get("")
@requires(Perm.SPIDER_READ)
def list_spiders(
    project_id: Optional[int] = None,
    team_id: Optional[int] = None,
    status: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取爬虫列表(带分页)"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=50)
    query = scope_spiders(db.query(Spider), db, current_user)

    if project_id:
        query = query.filter(Spider.project_id == project_id)
    if team_id:
        from app.models import Project
        query = query.filter(Spider.project_id.in_(db.query(Project.id).filter(Project.team_id == team_id)))
    if status:
        query = query.filter(Spider.status == status)

    # 获取总数
    total = query.count()

    # 获取分页数据（按创建时间倒序，最新在前）
    spiders = (
        query.order_by(Spider.created_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    return {
        "total": total,
        "items": [SpiderOut.from_spider(sp) for sp in spiders],
        "skip": skip,
        "limit": limit
    }


@router.get("/{spider_id}", response_model=SpiderOut)
@requires(Perm.SPIDER_READ)
def get_spider(
    spider_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取爬虫详情"""
    spider = get_spider_for_user(db, current_user, spider_id)

    # 查询部署节点信息（按 spider_id 关联，爬虫改名不受影响）
    from app.models import Schedule, Node
    schedules = db.query(Schedule).filter(
        Schedule.spider_id == spider.id,
        Schedule.node_id.isnot(None)
    ).all()

    deploy_nodes = []
    for s in schedules:
        node = db.get(Node, s.node_id)
        if node:
            deploy_nodes.append({
                "id": node.id,
                "name": node.name,
                "host": node.ssh_host or node.host,
                "port": node.ssh_port or node.port,
                "status": node.status
            })

    return SpiderOut.from_spider(spider, deploy_nodes)


@router.post("", response_model=SpiderOut, status_code=status.HTTP_201_CREATED)
@audit_action("spider.create", "spider")
@requires(Perm.SPIDER_CREATE)
def create_spider(
    spider_data: SpiderCreate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """手工登记一个爬虫（V3 P3：爬虫由版本静态发现；这里只登记 spider name）。

    - 需要项目所属团队的 spider:create；
    - 兼容旧前端：未给 name 时使用 spider_name 作为 name；git_* 字段忽略（代码源在项目上）。
    """
    project = get_project_for_user(db, current_user, spider_data.project_id, Perm.SPIDER_CREATE)

    raw_name = spider_data.name or spider_data.spider_name
    name = (raw_name or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="缺少爬虫名称（name）")
    if len(name) > 128:
        raise HTTPException(status_code=400, detail="爬虫名称过长")

    existing = db.query(Spider).filter(
        Spider.project_id == spider_data.project_id,
        Spider.name == name
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="该项目下已存在同名爬虫")

    _param_data = spider_data.model_dump(exclude_unset=True)
    _validate_spider_params(db, _param_data)
    _check_entry_file(spider_data.entry_file)
    new_spider = Spider(
        name=name,
        project_id=project.id,
        team_id=project.team_id,
        description=spider_data.description,
        spider_type=spider_data.spider_type or "crawlo",
        status="active",
        module=spider_data.module,
        class_name=spider_data.class_name,
        missing=False,
        enabled=True if spider_data.enabled is None else bool(spider_data.enabled),
        max_concurrent=spider_data.max_concurrent,
        config=spider_data.config,
        default_args=_param_data.get("default_args"),
        default_settings=_param_data.get("default_settings"),
        default_env=_param_data.get("default_env"),
        timeout_seconds=_param_data.get("timeout_seconds"),
        retry_policy=_param_data.get("retry_policy"),
        runtime=_param_data.get("runtime"),
        checkpoint_enabled=bool(_param_data.get("checkpoint_enabled") or False),
        checkpoint_keep_runs=(_param_data.get("checkpoint_keep_runs") or 5),
        # 旧字段仅兼容回显
        spider_name=spider_data.spider_name,
        entry_file=spider_data.entry_file,
    )
    db.add(new_spider)
    db.flush()
    data = {k: v for k, v in {
        "name": name, "project_id": project.id, "description": spider_data.description,
        "module": spider_data.module, "class_name": spider_data.class_name,
        "enabled": new_spider.enabled, "spider_type": "crawlo",
    }.items() if v is not None}
    audit.log(resource=new_spider, changes={k: {"from": None, "to": v} for k, v in data.items()})
    db.commit()
    db.refresh(new_spider)
    return SpiderOut.from_spider(new_spider)


SCRIPT_ENTRY_REJECTED = "V3 只支持 Crawlo 爬虫（crawlo run）：entry_file 只能为空或 run.py，不支持自定义脚本入口"


def _check_entry_file(value: Optional[str], *, current: Optional[str] = None) -> None:
    """决策 2：不支持非 Crawlo 爬虫。entry_file 为空或为 run.py（规则同 crawlo_command.uses_crawlo_cli）才允许；
    存量脚本入口保持可运行：修改时原样提交同一个值不报错，允许清空，但不允许改成另一个脚本。"""
    from app.services.crawlo_command import uses_crawlo_cli
    if uses_crawlo_cli(value):
        return
    if current is not None and str(value).strip() == str(current).strip():
        return
    raise HTTPException(status_code=422, detail=SCRIPT_ENTRY_REJECTED)


@router.put("/{spider_id}", response_model=SpiderOut)
@router.patch("/{spider_id}", response_model=SpiderOut)
@audit_action("spider.update", "spider")
@requires(Perm.SPIDER_WRITE)
def update_spider(
    spider_id: int,
    spider_data: SpiderUpdate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """更新爬虫设置（spider:write）"""
    spider = get_spider_for_user(db, current_user, spider_id, Perm.SPIDER_WRITE)

    # 更新字段
    update_data = spider_data.dict(exclude_unset=True)
    _validate_spider_params(db, update_data)
    if "entry_file" in update_data:
        _check_entry_file(update_data["entry_file"], current=spider.entry_file)

    # 校验 Git 凭据引用（显式传 null 表示清除引用）
    if "git_credential_id" in update_data and update_data["git_credential_id"] \
            and update_data["git_credential_id"] != spider.git_credential_id:
        team_id = spider.project.team_id if spider.project is not None else spider.team_id
        git_url = update_data.get("git_url") or spider.git_url or (
            spider.project.git_url if spider.project is not None else None)
        _check_shared_credential(db, current_user, update_data["git_credential_id"],
                                 project_team_id=team_id, git_url=git_url)

    changes = diff_changes(spider, update_data)
    for key, value in update_data.items():
        setattr(spider, key, value)
    audit.log(resource=spider, changes=changes)

    # 生命周期同步：爬虫改名 → 同步冗余展示列 schedule.spider_name（统一用 name）
    if "name" in update_data:
        from app.models import Schedule
        db.query(Schedule).filter(Schedule.spider_id == spider.id).update(
            {"spider_name": spider.name}
        )

    db.commit()
    db.refresh(spider)

    return SpiderOut.from_spider(spider)


@router.delete("/{spider_id}")
@audit_action("spider.delete", "spider")
@requires(Perm.SPIDER_DELETE)
def delete_spider(
    spider_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """删除爬虫（spider:delete）"""
    spider = get_spider_for_user(db, current_user, spider_id, Perm.SPIDER_DELETE)

    # 生命周期同步：删除爬虫 → 软删除其调度并移除 job（任务历史保留）
    from app.models import Schedule, TaskInstance
    from app.services.scheduler_service import get_scheduler_service
    scheduler = get_scheduler_service()
    for sched in db.query(Schedule).filter(Schedule.spider_id == spider.id).all():
        scheduler.remove_schedule(sched.id)
        # B3：软删除调度（保留行 + schedule_id 关联），不置空 task_instance.schedule_id
        from app.core.time_utils import cn_now
        sched.deleted_at = cn_now()
        sched.enabled = False
        sched.next_fire_at = None
        sched.next_run_time = None
    db.flush()

    # 解除任务历史对爬虫的外键引用（历史保留，仅断开关联）
    db.query(TaskInstance).filter(TaskInstance.spider_id == spider.id).update(
        {"spider_id": None}, synchronize_session=False
    )

    audit.log(resource=spider, team_id=spider.project.team_id if spider.project else spider.team_id)
    db.delete(spider)
    db.commit()
    return {"message": "删除成功"}


# ==================== 爬虫运行控制 ====================

@router.post("/{spider_id}/run")
@audit_action("task.run", "spider")
@requires(Perm.TASK_RUN)
def run_spider(
    spider_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    body: RunSpiderRequest = RunSpiderRequest(),
):
    """运行爬虫（旧入口，保留一个版本；内部转调统一创建服务 run_service.create_run，同 POST /runs）"""
    from app.services.run_service import RunCreateError, create_run

    get_spider_for_user(db, current_user, spider_id, Perm.TASK_RUN)
    try:
        return create_run(
            db,
            spider_id=spider_id,
            target=body.target,
            node_id=body.node_id,
            settings=body.settings,
            spider_args=body.spider_args,
            background_tasks=background_tasks,
            memory_limit=body.memory_limit,
            cpu_limit=body.cpu_limit,
            legacy_args=body.args,
            env=body.env,
            timeout_seconds=body.timeout_seconds,
            actor=current_user,
            trigger="manual",
        )
    except RunCreateError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{spider_id}/stop")
@audit_action("task.stop", "spider")
@requires(Perm.TASK_RUN)
async def stop_spider(
    spider_id: int,
    task_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """停止爬虫（task:run）"""
    spider = get_spider_for_user(db, current_user, spider_id, Perm.TASK_RUN)

    from app.models import TaskInstance, TaskStatus

    if task_id:
        # 停止指定任务
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="任务不存在")
        task = db.query(TaskInstance).filter(
            TaskInstance.id == tid, TaskInstance.spider_id == spider.id
        ).first()
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")

        target_tasks = [task]
    else:
        # 停止该爬虫所有运行中的任务
        target_tasks = db.query(TaskInstance).filter(
            TaskInstance.spider_id == spider_id,
            TaskInstance.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED])
        ).all()

    stopped = []
    errors = []

    from app.services.task_service import TaskStopError, stop_task_instance

    for task in target_tasks:
        try:
            # 统一停止逻辑：找得到句柄才停；找不到时不改状态（不再无条件写 CANCELLED）
            await stop_task_instance(db, task)
            stopped.append(str(task.id))
        except TaskStopError as e:
            errors.append(f"Task {task.id}: {e}")
        except Exception as e:
            errors.append(f"Task {task.id}: {str(e)}")

    audit.log(resource=spider, detail=f"stopped={stopped} errors={len(errors)}",
              result="success" if not errors else "failed")
    db.commit()

    return {
        "message": f"已停止 {len(stopped)} 个任务",
        "spider_id": spider_id,
        "stopped_tasks": stopped,
        "errors": errors if errors else None
    }


# ==================== 爬虫代码管理（V3 P3：只读浏览 + 旧上传 / 克隆转调项目版本） ====================

def _current_revision(db: Session, project):
    if project is None or not getattr(project, "current_revision_id", None):
        return None
    from app.models import CodeRevision
    return db.query(CodeRevision).filter(CodeRevision.id == project.current_revision_id).first()


@router.get("/{spider_id}/files/tree")
@requires(Perm.CODE_READ)
def get_spider_file_tree(
    spider_id: int,
    path: str = "",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取爬虫文件树（V3 P3：读项目当前版本的代码包，只读；无当前版本时兼容旧代码目录）"""
    from app.services import code_revision as revisions
    from app.services import project_revisions as pr

    spider = get_spider_for_user(db, current_user, spider_id, Perm.CODE_READ)
    rev = _current_revision(db, spider.project)
    if rev is not None:
        try:
            return pr.browse_tree(rev, path=path, max_depth=3)
        except revisions.RevisionUnavailable as e:
            raise HTTPException(status_code=400, detail=str(e))

    # 兼容 P1/P2 遗留项目（没有项目当前版本）
    from app.services.file_service import FileService
    spider_code_dir = existing_spider_code_dir(spider.project_id, spider.id)
    if not spider_code_dir or not os.path.exists(spider_code_dir):
        return {"error": "项目还没有当前版本，也没有旧代码目录，请先上传代码包或同步 Git"}
    try:
        file_service = FileService(spider_code_dir)
        return file_service.get_file_tree(path, max_depth=3)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{spider_id}/files/content")
@requires(Perm.CODE_READ)
def get_spider_file_content(
    spider_id: int,
    path: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取爬虫文件内容（只读；项目当前版本优先，无版本时兼容旧代码目录）"""
    from app.services import code_revision as revisions
    from app.services import project_revisions as pr

    spider = get_spider_for_user(db, current_user, spider_id, Perm.CODE_READ)
    rev = _current_revision(db, spider.project)
    if rev is not None:
        try:
            return pr.browse_content(rev, path)
        except revisions.RevisionUnavailable as e:
            raise HTTPException(status_code=400, detail=str(e))

    from app.services.file_service import FileService
    spider_code_dir = existing_spider_code_dir(spider.project_id, spider.id)
    if not spider_code_dir:
        raise HTTPException(status_code=400, detail="爬虫代码目录不存在")
    file_service = FileService(spider_code_dir)
    result = file_service.read_file(path)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ==================== 旧上传 / 克隆：转调项目版本（兼容过渡） ====================

@router.post("/{spider_id}/upload")
@audit_action("code.upload", "spider")
@requires(Perm.CODE_WRITE, Perm.PROJECT_WRITE, note="project:write 只决定项目无当前版本时是否自动发布")
def upload_spider_code(
    spider_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """旧接口兼容：上传代码包 → 在爬虫所属项目上创建版本（项目无当前版本时自动发布）。"""
    from app.services.project_revisions import browse_tree, create_revision_from_upload, revision_detail

    spider = get_spider_for_user(db, current_user, spider_id, Perm.CODE_WRITE)
    project = spider.project
    if project is None:
        raise HTTPException(status_code=400, detail="爬虫所属项目不存在")
    filename = file.filename or ""
    # 项目无当前版本时自动发布——发布需要 project:write，developer 走旧接口只生成版本、不发布
    can_publish = current_user.has(Perm.PROJECT_WRITE, project.team_id)
    rev, created = create_revision_from_upload(
        db, project, file, filename, created_by=getattr(current_user, "id", None), actor=current_user,
        auto_publish=can_publish,
    )
    audit.log(resource=spider, detail=f"project={project.id} revision={rev.id} digest={rev.digest[:12]} "
                                      f"file={filename[:128]}")
    db.commit()
    db.refresh(project)
    try:
        tree = browse_tree(rev)
    except Exception:
        tree = None
    return {
        "message": "代码上传成功",
        "revision": revision_detail(rev, project.current_revision_id),
        "created": created,
        "files": tree,
    }


def _clone_compat(db: Session, current_user: Principal, audit: AuditContext, spider_id: int):
    from types import SimpleNamespace
    from app.services.git_mirror import GitSyncError, sync_project_git
    from app.services.git_service import validate_git_url
    from app.services.project_revisions import browse_tree, publish_revision, revision_detail

    spider = get_spider_for_user(db, current_user, spider_id, Perm.CODE_WRITE)
    project = spider.project
    if project is None:
        raise HTTPException(status_code=400, detail="爬虫所属项目不存在")
    git_url = (project.git_url if (project.source_type or "upload") == "git" else None) or spider.git_url
    if not git_url:
        raise HTTPException(status_code=400, detail="该爬虫未配置 Git 仓库地址")
    try:
        validate_git_url(git_url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if (project.source_type or "upload") == "git" and project.git_url:
        target = project
        ref = project.git_ref or "main"
    else:
        ref = spider.git_branch or "main"
        target = SimpleNamespace(
            id=project.id, team_id=project.team_id, git_url=git_url, git_ref=ref, subdir=None,
            git_credential_id=spider.git_credential_id or project.git_credential_id,
        )
    try:
        result = sync_project_git(
            db, target, ref=ref, created_by=getattr(current_user, "id", None),
            actor=current_user, validate_url=bool(project.git_url and (project.source_type or "upload") == "git"),
        )
    except GitSyncError as e:
        raise HTTPException(status_code=400, detail=str(e))
    rev = result["revision"]
    if project.current_revision_id is None and rev.status == "ready":
        publish_revision(db, project, rev, actor=current_user)
    audit.log(resource=spider, detail=f"project={project.id} revision={rev.id} commit={result['commit'][:12]}")
    db.commit()
    db.refresh(project)
    try:
        tree = browse_tree(rev)
    except Exception:
        tree = None
    return {
        "message": "Git 仓库克隆成功",
        "revision": revision_detail(rev, project.current_revision_id),
        "created": result["created"],
        "files": tree,
    }


@router.post("/{spider_id}/git/clone")
@audit_action("code.git.clone", "spider")
@requires(Perm.CODE_WRITE)
def clone_spider_git_repo(
    spider_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """旧接口兼容：从 Git 同步项目代码（生成项目版本；项目无当前版本时自动发布）。"""
    return _clone_compat(db, current_user, audit, spider_id)


@router.post("/{spider_id}/clone")
@audit_action("code.git.clone", "spider")
@requires(Perm.CODE_WRITE)
def clone_spider_alias(
    spider_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_current_user),
    audit: AuditContext = Depends(get_audit),
):
    """旧接口别名（/{id}/clone）"""
    return _clone_compat(db, current_user, audit, spider_id)


# ==================== Git 只读信息（写操作已下线） ====================

def _get_git_service(spider_id: int, db: Session, current_user: Principal, perm: str = Perm.CODE_READ):
    """旧工作区 GitService（只读状态 / 分支）：仅当旧代码目录存在时可用"""
    from app.services.git_service import GitService
    from app.services.credential_service import (
        CredentialError, resolve_spider_git_credentials,
    )

    spider = get_spider_for_user(db, current_user, spider_id, perm)

    code_dir = existing_spider_code_dir(spider.project_id, spider.id)
    if not code_dir:
        raise HTTPException(status_code=400, detail="爬虫代码目录不存在")

    try:
        git_cred = resolve_spider_git_credentials(db, spider, actor=current_user)
    except CredentialError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return spider, GitService(git_cred, code_dir)


@router.get("/{spider_id}/git/status")
@requires(Perm.CODE_READ)
def get_git_status(
    spider_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取仓库状态（只读）：当前分支/改动文件数/领先落后远程"""
    from app.services.git_service import GitOperationError

    spider = get_spider_for_user(db, current_user, spider_id, Perm.CODE_READ)
    if not existing_spider_code_dir(spider.project_id, spider.id):
        return {"is_repo": False, "detail": "项目使用 Git 镜像同步（无本地工作区）", "mirror_sync": True}
    _, git = _get_git_service(spider_id, db, current_user)
    if not git.is_repo():
        return {"is_repo": False, "detail": "代码目录不是 Git 仓库"}
    try:
        return {"is_repo": True, **git.status()}
    except GitOperationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{spider_id}/git/branches")
@requires(Perm.CODE_READ)
def get_git_branches(
    spider_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取分支列表（只读）"""
    from app.services.git_service import GitOperationError

    spider = get_spider_for_user(db, current_user, spider_id, Perm.CODE_READ)
    if not existing_spider_code_dir(spider.project_id, spider.id):
        project = spider.project
        if project is not None and (project.source_type or "upload") == "git":
            from app.services import git_mirror
            data = git_mirror.branches(project.id)
            return {"current": project.git_ref, "local": data["branches"], "remote": [], "tags": data["tags"]}
        raise HTTPException(status_code=400, detail="爬虫代码目录不存在")
    _, git = _get_git_service(spider_id, db, current_user)
    try:
        return git.branches()
    except GitOperationError as e:
        raise HTTPException(status_code=400, detail=str(e))

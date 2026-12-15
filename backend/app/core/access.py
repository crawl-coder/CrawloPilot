"""
资源归属与权限校验（V3 P1）

规则（docs/v3-refactor-plan.md 4.1 节）：
- 资源归属以项目的 team_id 为准（爬虫 / 调度 / 任务经项目归属到团队；spider.team_id、schedule.team_id
  是冗余列，便于筛选与审计）。
- 平台管理员（is_superuser）可访问全部资源。
- 团队成员按角色拥有权限码（core.permissions）。读用 *:read，写操作按对应权限码。
- 看不见（不是该团队成员，或者没有 *:read）→ 404，与"不存在"不可区分；
  看得见但没有写权限 → 403。两种拒绝都记 denied 审计。
- P0 的过渡规则"不属于任何团队的用户视为默认团队成员"已删除：迁移 p1_accounts 已把这些用户
  显式加入默认团队。

函数接受 Principal（推荐）或 User（服务层旧调用），统一转成 Principal。
"""
from typing import Optional, Set

from fastapi import HTTPException, status
from sqlalchemy import false, or_
from sqlalchemy.orm import Query, Session

from app.core.permissions import Perm, Principal, as_principal, authorize, mark_denied
from app.models import Project, ProjectStatus, Schedule, Spider, TaskInstance, Team


def is_admin(user) -> bool:
    """平台管理员（读 is_superuser；限定团队的 API Token 不算）"""
    if user is None:
        return False
    if isinstance(user, Principal):
        return user.is_superuser
    return bool(getattr(user, "is_superuser", False))


def _live_project_filter():
    """未删除的项目（status 为空的存量行视为未删除）。已删除项目及其爬虫 / 调度 / 版本 / 文件对外一律 404。"""
    return or_(Project.status.is_(None), Project.status != ProjectStatus.DELETED)


def _live_project_ids(db: Session):
    return db.query(Project.id).filter(_live_project_filter())


def is_project_deleted(project: Optional[Project]) -> bool:
    if project is None:
        return False
    status_value = getattr(project.status, "value", project.status)
    return status_value == ProjectStatus.DELETED.value


def _not_found(detail: str):
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _to_int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _read_perm_of(perm: str) -> str:
    """写权限对应的"能看见"权限：spider:write → spider:read；code:* → spider:read 等"""
    group = perm.split(":", 1)[0]
    return {
        "code": Perm.SPIDER_READ,
        "task": Perm.TASK_READ,
        "schedule": Perm.SCHEDULE_READ,
        "spider": Perm.SPIDER_READ,
        "project": Perm.PROJECT_READ,
    }.get(group, f"{group}:read")


def _check(principal: Principal, team_id: Optional[int], perm: str, detail: str, resource=None) -> None:
    """先判断能否看见（否则 404），再判断有没有 perm（否则 403）"""
    read_perm = _read_perm_of(perm)
    if team_id is None or not principal.has(read_perm, team_id):
        if team_id is not None:
            # 资源存在但看不见：对外仍是 404，审计里记 denied
            mark_denied(principal, perm, team_id, resource)
        raise _not_found(detail)
    if perm != read_perm:
        authorize(principal, perm, team_id, resource=resource)
    principal.audit_state["team_id"] = team_id


# ==================== 团队 ====================

def visible_team_ids(principal, perm: str) -> Optional[Set[int]]:
    """拥有 perm 的团队；None 表示全部（平台管理员）"""
    return as_principal(principal).team_ids_with(perm)


def ensure_team_permission(db: Session, principal, team_id, perm: str) -> Team:
    """在指定团队做某事（如新建项目）：团队不存在 / 已归档 / 看不见 → 404，看得见但无权 → 403"""
    p = as_principal(principal, db)
    tid = _to_int(team_id)
    team = db.query(Team).filter(Team.id == tid, Team.archived_at.is_(None)).first() if tid is not None else None
    if team is None:
        raise _not_found("团队不存在")
    # 能看见团队 = 在该团队有任意权限（API Token 的作用域可能不含 team:read）
    if not p.permissions(tid):
        mark_denied(p, perm, tid)
        raise _not_found("团队不存在")
    authorize(p, perm, tid)
    p.audit_state["team_id"] = tid
    return team


def ensure_team_member(db: Session, user, team_id: int) -> None:
    """兼容 P0：创建项目等场景要求在目标团队有 project:write"""
    ensure_team_permission(db, user, team_id, Perm.PROJECT_WRITE)


# ==================== 列表过滤 ====================

def _filter_team(query: Query, column, team_ids: Optional[Set[int]]) -> Query:
    if team_ids is None:
        return query
    if not team_ids:
        return query.filter(false())
    return query.filter(column.in_(team_ids))


def scope_projects(query: Query, db: Session, user, perm: str = Perm.PROJECT_READ) -> Query:
    """可见项目（排除已删除项目）"""
    query = query.filter(_live_project_filter())
    return _filter_team(query, Project.team_id, as_principal(user, db).team_ids_with(perm))


def _visible_project_ids(db: Session, team_ids: Set[int]):
    return db.query(Project.id).filter(Project.team_id.in_(team_ids))


def scope_spiders(query: Query, db: Session, user, perm: str = Perm.SPIDER_READ) -> Query:
    """可见爬虫（排除已删除项目下的爬虫）"""
    query = query.filter(or_(Spider.project_id.is_(None), Spider.project_id.in_(_live_project_ids(db))))
    team_ids = as_principal(user, db).team_ids_with(perm)
    if team_ids is None:
        return query
    if not team_ids:
        return query.filter(false())
    return query.filter(Spider.project_id.in_(_visible_project_ids(db, team_ids)))


def scope_schedules(query: Query, db: Session, user, perm: str = Perm.SCHEDULE_READ) -> Query:
    """可见调度（排除已删除项目下的调度）"""
    query = query.filter(or_(Schedule.project_id.is_(None), Schedule.project_id.in_(_live_project_ids(db))))
    team_ids = as_principal(user, db).team_ids_with(perm)
    if team_ids is None:
        return query
    if not team_ids:
        return query.filter(false())
    return query.filter(Schedule.project_id.in_(_visible_project_ids(db, team_ids)))


def scope_tasks(query: Query, db: Session, user, perm: str = Perm.TASK_READ) -> Query:
    """任务归属：经爬虫 → 项目；爬虫已删除（spider_id 为空）的历史任务经调度 → 项目。
    两者都断开的孤儿任务只有平台管理员可见。"""
    team_ids = as_principal(user, db).team_ids_with(perm)
    if team_ids is None:
        return query
    if not team_ids:
        return query.filter(false())
    project_ids = _visible_project_ids(db, team_ids)
    spider_ids = db.query(Spider.id).filter(Spider.project_id.in_(project_ids))
    schedule_ids = db.query(Schedule.id).filter(Schedule.project_id.in_(project_ids))
    return query.filter(or_(
        TaskInstance.spider_id.in_(spider_ids),
        TaskInstance.schedule_id.in_(schedule_ids),
    ))


# ==================== 按 ID 取资源 ====================

def project_team_id(project: Optional[Project]) -> Optional[int]:
    return project.team_id if project is not None else None


def task_team_id(db: Session, task: Optional[TaskInstance]) -> Optional[int]:
    if task is None:
        return None
    if task.spider_id:
        spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
        if spider is not None and spider.project is not None:
            return spider.project.team_id
    if task.schedule_id:
        sched = db.query(Schedule).filter(Schedule.id == task.schedule_id).first()
        if sched is not None and sched.project is not None:
            return sched.project.team_id
    return None


def can_access_project(db: Session, user, project: Optional[Project], perm: str = Perm.PROJECT_READ) -> bool:
    if project is None:
        return False
    return as_principal(user, db).has(perm, project.team_id)


def get_project_for_user(db: Session, user, project_id, perm: str = Perm.PROJECT_READ) -> Project:
    p = as_principal(user, db)
    pid = _to_int(project_id)
    project = db.query(Project).filter(Project.id == pid).first() if pid is not None else None
    if is_project_deleted(project):
        raise _not_found("Project not found")
    _check(p, project_team_id(project), perm, "Project not found", resource=("project", pid))
    return project


def get_spider_for_user(db: Session, user, spider_id, perm: str = Perm.SPIDER_READ) -> Spider:
    p = as_principal(user, db)
    sid = _to_int(spider_id)
    spider = db.query(Spider).filter(Spider.id == sid).first() if sid is not None else None
    if spider is not None and is_project_deleted(spider.project):
        raise _not_found("爬虫不存在")
    team_id = spider.project.team_id if spider is not None and spider.project is not None else None
    _check(p, team_id, perm, "爬虫不存在", resource=("spider", sid))
    return spider


def can_access_task(db: Session, user, task: Optional[TaskInstance], perm: str = Perm.TASK_READ) -> bool:
    team_id = task_team_id(db, task)
    if task is None:
        return False
    p = as_principal(user, db)
    if team_id is None:
        # 孤儿任务：只有平台管理员
        return p.is_superuser and p.has(perm)
    return p.has(perm, team_id)


def get_task_for_user(db: Session, user, task_id, perm: str = Perm.TASK_READ) -> TaskInstance:
    p = as_principal(user, db)
    tid = _to_int(task_id)
    task = db.query(TaskInstance).filter(TaskInstance.id == tid).first() if tid is not None else None
    team_id = task_team_id(db, task)
    if task is not None and team_id is None and p.is_superuser:
        authorize(p, perm)
        return task
    _check(p, team_id, perm, "Task not found", resource=("task", tid))
    return task


def get_schedule_for_user(db: Session, user, schedule_id, perm: str = Perm.SCHEDULE_READ) -> Schedule:
    p = as_principal(user, db)
    sid = _to_int(schedule_id)
    sched = db.query(Schedule).filter(Schedule.id == sid).first() if sid is not None else None
    if sched is not None and is_project_deleted(sched.project):
        raise _not_found("调度不存在")
    team_id = sched.project.team_id if sched is not None and sched.project is not None else None
    _check(p, team_id, perm, "调度不存在", resource=("schedule", sid))
    return sched

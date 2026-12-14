"""
资源归属校验（S2 最小版）

规则：
- 管理员（拥有 admin 角色，与 require_admin 判断方式一致）可访问全部资源；
- 普通用户只能访问其所属团队（team_member）的项目，以及项目下的爬虫 / 任务 / 调度 /
  文件 / Git / 日志；
- 无归属时一律返回 404（与"不存在"不可区分，不泄露资源是否存在）。

【过渡规则，P0 专用】
现有版本没有任何写入 team_member 的入口，存量部署里普通用户基本都没有团队归属。
为避免升级后所有人都看不到任何东西：用户不属于任何团队时，视为属于"默认团队"
（最早创建的团队，按 created_at、id 升序取第一个）。
P1 提供团队成员管理后删除这条回退（见 docs/v3-refactor-plan.md 第 7 节 P1）。
"""
from typing import Optional, Set

from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.models import Project, Schedule, Spider, TaskInstance, Team, TeamMember, User


def is_admin(user: Optional[User]) -> bool:
    """与 core.dependencies.require_admin 相同的判断方式"""
    return bool(user) and any(r.name == "admin" for r in (user.roles or []))


def _default_team_id(db: Session) -> Optional[int]:
    """过渡规则：最早创建的团队"""
    team = db.query(Team).order_by(Team.created_at.asc(), Team.id.asc()).first()
    return team.id if team else None


def user_team_ids(db: Session, user: User) -> Set[int]:
    """用户的有效团队集合（含过渡规则：无团队 → 默认团队）"""
    ids = {
        tid for (tid,) in db.query(TeamMember.team_id).filter(TeamMember.user_id == user.id).all()
    }
    if not ids:
        # 过渡规则（P0）：未加入任何团队的用户视为默认团队成员
        default_id = _default_team_id(db)
        if default_id is not None:
            ids = {default_id}
    return ids


def _not_found(detail: str):
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _to_int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ==================== 团队成员资格 ====================

def ensure_team_member(db: Session, user: User, team_id: int) -> None:
    """创建项目等场景：调用者必须属于目标团队（管理员不限）。

    团队不存在或不属于该用户时都返回 404，不区分两者。"""
    if db.query(Team.id).filter(Team.id == team_id).first() is None:
        raise _not_found("团队不存在")
    if is_admin(user):
        return
    if team_id not in user_team_ids(db, user):
        raise _not_found("团队不存在")


# ==================== 列表过滤 ====================

def _visible_project_ids(db: Session, user: User):
    """当前用户可见项目 ID 的子查询"""
    return db.query(Project.id).filter(Project.team_id.in_(user_team_ids(db, user)))


def scope_projects(query: Query, db: Session, user: User) -> Query:
    if is_admin(user):
        return query
    return query.filter(Project.team_id.in_(user_team_ids(db, user)))


def scope_spiders(query: Query, db: Session, user: User) -> Query:
    if is_admin(user):
        return query
    return query.filter(Spider.project_id.in_(_visible_project_ids(db, user)))


def scope_schedules(query: Query, db: Session, user: User) -> Query:
    if is_admin(user):
        return query
    return query.filter(Schedule.project_id.in_(_visible_project_ids(db, user)))


def scope_tasks(query: Query, db: Session, user: User) -> Query:
    """任务归属：经爬虫 → 项目；爬虫已删除（spider_id 为空）的历史任务经调度 → 项目。
    两者都断开的孤儿任务只有管理员可见。"""
    if is_admin(user):
        return query
    project_ids = _visible_project_ids(db, user)
    spider_ids = db.query(Spider.id).filter(Spider.project_id.in_(project_ids))
    schedule_ids = db.query(Schedule.id).filter(Schedule.project_id.in_(project_ids))
    return query.filter(or_(
        TaskInstance.spider_id.in_(spider_ids),
        TaskInstance.schedule_id.in_(schedule_ids),
    ))


# ==================== 按 ID 取资源 ====================

def can_access_project(db: Session, user: User, project: Optional[Project]) -> bool:
    if project is None:
        return False
    if is_admin(user):
        return True
    return project.team_id in user_team_ids(db, user)


def get_project_for_user(db: Session, user: User, project_id) -> Project:
    pid = _to_int(project_id)
    project = db.query(Project).filter(Project.id == pid).first() if pid is not None else None
    if not can_access_project(db, user, project):
        raise _not_found("Project not found")
    return project


def get_spider_for_user(db: Session, user: User, spider_id) -> Spider:
    sid = _to_int(spider_id)
    spider = db.query(Spider).filter(Spider.id == sid).first() if sid is not None else None
    if spider is None or not can_access_project(db, user, spider.project):
        raise _not_found("爬虫不存在")
    return spider


def can_access_task(db: Session, user: User, task: Optional[TaskInstance]) -> bool:
    if task is None:
        return False
    if is_admin(user):
        return True
    if task.spider_id:
        spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
        if spider is not None:
            return can_access_project(db, user, spider.project)
    if task.schedule_id:
        sched = db.query(Schedule).filter(Schedule.id == task.schedule_id).first()
        if sched is not None:
            return can_access_project(db, user, sched.project)
    return False


def get_task_for_user(db: Session, user: User, task_id) -> TaskInstance:
    tid = _to_int(task_id)
    task = db.query(TaskInstance).filter(TaskInstance.id == tid).first() if tid is not None else None
    if not can_access_task(db, user, task):
        raise _not_found("Task not found")
    return task


def get_schedule_for_user(db: Session, user: User, schedule_id) -> Schedule:
    sid = _to_int(schedule_id)
    sched = db.query(Schedule).filter(Schedule.id == sid).first() if sid is not None else None
    if sched is None or not can_access_project(db, user, sched.project):
        raise _not_found("调度不存在")
    return sched

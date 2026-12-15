"""
治理与升级待办（V3 P5，计划第 7 节 P5、第 8 节"旧执行器"）

1. 调度自动暂停（``pause_schedules_without_agent``）：旧执行器关闭（``LEGACY_EXECUTORS=false``，3.0 默认）时，
   调度进程启动时与每 ``SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS`` 秒检查一次启用中的调度，目标"跑不了"的
   自动停用（``enabled=False``），写 ``schedule.paused_reason / paused_at``、一条
   ``schedule_fire(outcome='paused_no_agent')`` 与一条系统审计 ``schedule.auto_pause``。

   规则（``schedule_agent_problem``）：

   | 调度目标 | 暂停条件 |
   |---|---|
   | 旧节点（``node_id``，无 ``target``） | 总是暂停（旧执行器已关闭） |
   | ``{"server_id": n}`` | 服务器不存在，或该服务器没有安装 Agent v1（``token_hash`` 为空） |
   | ``{"labels": {...}}`` | 没有任何一台**团队可见、非本机、已安装 Agent v1、标签全部匹配**的服务器 |
   | ``{"any": true}`` | 没有任何一台团队可见、非本机、已安装 Agent v1 的服务器 |
   | 不选目标（本地执行） | 不暂停：本地执行由 ``LOCAL_EXECUTOR_ENABLED`` 管，与旧执行器开关无关 |

   "可见"= 服务器 ``team_id`` 为空（全平台共享）或等于调度所属团队；不看在线状态与人设状态
   （离线 / 排空是临时的，不该停用调度）。旧执行器开启时不做任何暂停。

2. 升级待办（``collect_todos``）：供 ``GET /api/v1/governance/todos``。
"""
from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Set

from sqlalchemy import exists, or_

from app.core.config import settings
from app.core.time_utils import cn_now
from app.models import (
    AlertRule, AlertRuleChannel, AuditLog, GitCredential, Node, Project, ProjectStatus, Schedule, ScheduleFire,
    Server, Team, User, UserStatus,
)

logger = logging.getLogger(__name__)

PAUSE_OUTCOME = "paused_no_agent"
PAUSE_ACTION = "schedule.auto_pause"
# 只对平台管理员账号做弱口令试探（bcrypt 较慢，限定数量）
WEAK_PASSWORDS = ("admin", "admin123", "admin@123", "123456", "12345678", "password", "crawlopilot")
WEAK_CHECK_MAX_USERS = 20
# (user_id, password_hash) → 是否弱口令；改密后哈希变化自然失效（bcrypt 每次试探约 0.2s，不重复算）
_WEAK_CACHE: Dict[tuple, bool] = {}


# ==================== 调度自动暂停 ====================

def server_has_agent_v1(server: Optional[Server]) -> bool:
    """已注册 Agent v1（持有节点令牌）"""
    return server is not None and bool(server.token_hash)


def _schedule_team_id(schedule: Schedule) -> Optional[int]:
    project = getattr(schedule, "project", None)
    return project.team_id if project is not None else schedule.team_id


def _visible(server: Server, team_id: Optional[int]) -> bool:
    return server.team_id is None or (team_id is not None and int(server.team_id) == int(team_id))


def _labels_match(server: Server, wanted: dict) -> bool:
    have = server.labels if isinstance(server.labels, dict) else {}
    return all(k in have and str(have[k]) == str(v) for k, v in wanted.items())


def schedule_agent_problem(db, schedule: Schedule, *, agent_servers: Optional[List[Server]] = None) -> Optional[str]:
    """调度目标在旧执行器关闭后跑不了的原因；能跑返回 None。规则见模块说明。"""
    target = schedule.target if isinstance(schedule.target, dict) and schedule.target else None
    if target is None:
        if schedule.node_id:
            node = db.get(Node, schedule.node_id)
            name = node.name if node is not None else f"#{schedule.node_id}"
            server = db.get(Server, node.server_id) if node is not None and node.server_id else None
            where = f"（服务器 {server.name}）" if server is not None else ""
            return f"目标是旧执行器节点 {name}{where}，旧执行器已关闭；请为该服务器安装 Agent v1 并改用服务器目标"
        return None  # 本地执行：不受旧执行器开关影响
    team_id = _schedule_team_id(schedule)
    if target.get("server_id"):
        server = db.get(Server, int(target["server_id"]))
        if server is None:
            return f"目标服务器 #{target['server_id']} 不存在"
        if not server_has_agent_v1(server):
            return f"目标服务器 {server.name} 没有安装 Agent v1"
        return None
    if agent_servers is None:
        agent_servers = _agent_servers(db)
    candidates = [s for s in agent_servers if not s.is_local and _visible(s, team_id)]
    wanted = target.get("labels")
    if isinstance(wanted, dict) and wanted:
        if not any(_labels_match(s, wanted) for s in candidates):
            text = ", ".join(f"{k}={v}" for k, v in wanted.items())
            return f"没有任何已安装 Agent v1 的服务器匹配标签 {text}"
        return None
    if target.get("any") and not candidates:
        return "没有任何已安装 Agent v1 的可用服务器（目标为任意服务器）"
    return None


def _agent_servers(db) -> List[Server]:
    return db.query(Server).filter(Server.token_hash.isnot(None)).all()


def _system_audit(db, schedule: Schedule, reason: str) -> None:
    db.add(AuditLog(
        actor_type="system", username="system", team_id=_schedule_team_id(schedule),
        action=PAUSE_ACTION, result="success", resource_type="schedule", resource_id=str(schedule.id),
        resource_name=schedule.name or schedule.spider_name,
        changes={"enabled": {"from": True, "to": False}, "paused_reason": {"from": None, "to": reason}},
        detail="调度进程自动暂停：目标没有 Agent v1（LEGACY_EXECUTORS=false）",
        created_at=cn_now(),
    ))


def pause_schedules_without_agent(db=None, *, now=None) -> List[dict]:
    """检查并暂停目标没有 Agent v1 的启用调度。返回 [{schedule_id, reason}]。旧执行器开启时不做任何事。"""
    from app.core.database import SessionLocal
    from app.services import schedule_engine

    if settings.LEGACY_EXECUTORS:
        return []
    own = db is None
    db = db or SessionLocal()
    paused: List[dict] = []
    try:
        now = now or cn_now()
        agent_servers = _agent_servers(db)
        rows = (db.query(Schedule)
                .filter(Schedule.enabled == True, Schedule.deleted_at.is_(None))  # noqa: E712
                .order_by(Schedule.id).all())
        for sched in rows:
            reason = schedule_agent_problem(db, sched, agent_servers=agent_servers)
            if not reason:
                continue
            reason = reason[:255]
            sched.enabled = False
            sched.paused_reason = reason
            sched.paused_at = now
            schedule_engine.sync_next_fields(sched, None)
            db.add(ScheduleFire(schedule_id=sched.id, scheduled_for=None, outcome=PAUSE_OUTCOME,
                                message=reason, created_at=now))
            _system_audit(db, sched, reason)
            paused.append({"schedule_id": sched.id, "reason": reason})
        db.commit()
        if paused:
            logger.warning(f"旧执行器已关闭：自动暂停 {len(paused)} 个目标没有 Agent v1 的调度，"
                           f"见 GET /api/v1/governance/todos")
        return paused
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()


# ==================== 升级待办 ====================

def _team_names(db, ids: Iterable[Optional[int]]) -> Dict[int, str]:
    ids = {int(i) for i in ids if i is not None}
    if not ids:
        return {}
    return {t.id: t.name for t in db.query(Team).filter(Team.id.in_(sorted(ids))).all()}


def _item(key: str, title: str, suggestion: str, rows: List[dict], *, count: Optional[int] = None,
          platform_only: bool = False) -> dict:
    return {"key": key, "title": title, "suggestion": suggestion, "count": len(rows) if count is None else count,
            "items": rows, "platform_only": platform_only}


def _in_teams(column, team_ids: Optional[Set[int]]):
    """team_ids 为 None 表示全部"""
    if team_ids is None:
        return None
    return column.in_(sorted(team_ids) or [0])


def collect_todos(db, team_ids: Optional[Set[int]], *, platform: bool) -> dict:
    """升级待办。team_ids 为 None 表示全平台（platform:system）；否则只看这些团队的资源。

    platform=False 时不含平台级资源（共享服务器 / 旧节点、平台 / 个人凭据、平台级告警规则、用户口令计数）。"""
    items = []

    # ① 因无 Agent 被暂停的调度
    q = db.query(Schedule).filter(Schedule.paused_reason.isnot(None), Schedule.enabled == False,  # noqa: E712
                                  Schedule.deleted_at.is_(None))
    cond = _in_teams(Schedule.team_id, team_ids)
    if cond is not None:
        q = q.filter(cond)
    scheds = q.order_by(Schedule.paused_at.desc(), Schedule.id.desc()).all()
    names = _team_names(db, [s.team_id for s in scheds])
    items.append(_item(
        "paused_schedules", "因目标没有 Agent v1 被自动暂停的调度",
        "为目标服务器安装 Agent v1，或把调度目标改为已安装 Agent v1 的服务器 / 标签，然后重新启用",
        [{"id": s.id, "name": s.name or s.spider_name, "team_id": s.team_id, "team_name": names.get(s.team_id),
          "spider_id": s.spider_id, "reason": s.paused_reason,
          "paused_at": s.paused_at.isoformat() if s.paused_at else None,
          "suggestion": "改目标或安装 Agent v1 后重新启用"} for s in scheds]))

    # ② 仍是旧节点 / 未安装 Agent v1 的服务器
    rows = []
    q = db.query(Server).filter(Server.token_hash.is_(None))
    if not platform:
        q = q.filter(_in_teams(Server.team_id, team_ids if team_ids is not None else set()))
    servers = q.order_by(Server.id).all()
    names = _team_names(db, [s.team_id for s in servers])
    for s in servers:
        rows.append({"id": s.id, "kind": "server", "name": s.name, "host": s.host, "team_id": s.team_id,
                     "team_name": names.get(s.team_id), "agent_state": s.agent_state,
                     "suggestion": "在服务器详情里安装 Agent v1（管理通道一键安装或一行安装命令）"})
    if platform:
        for n in db.query(Node).order_by(Node.id).all():
            rows.append({"id": n.id, "kind": "node", "name": n.name, "host": n.host, "team_id": None,
                         "team_name": None, "connect_type": n.connect_type, "server_id": n.server_id,
                         "suggestion": "旧执行器节点（3.1 删除）：为所在服务器安装 Agent v1，调度与运行改用服务器目标"})
    items.append(_item("servers_without_agent", "仍是旧节点 / 未安装 Agent v1 的服务器",
                       "为服务器安装 Agent v1；旧节点在 3.1 删除", rows))
    # ②b 单用户隔离却设为全平台共享的服务器（决策 5：任务与 Agent 同权限，不能多团队共用）
    if platform:
        from app.services.server_service import single_user_shared_servers_todo
        items.append(single_user_shared_servers_todo(db))

    # ③ host 为空的 Git 凭据（只有管理员能用）
    q = db.query(GitCredential).filter(or_(GitCredential.host.is_(None), GitCredential.host == ""))
    if platform:
        if team_ids is not None:
            q = q.filter(or_(GitCredential.scope != "team", _in_teams(GitCredential.team_id, team_ids)))
    else:
        q = q.filter(GitCredential.scope == "team", _in_teams(GitCredential.team_id, team_ids or set()))
    creds = q.order_by(GitCredential.id).all()
    names = _team_names(db, [c.team_id for c in creds])
    items.append(_item(
        "credentials_without_host", "未绑定主机（host 为空）的 Git 凭据",
        "编辑凭据填写允许使用的主机（如 github.com）；host 为空的凭据只有平台管理员能用",
        [{"id": c.id, "name": c.name, "scope": c.scope or "platform", "team_id": c.team_id,
          "team_name": names.get(c.team_id), "owner_user_id": c.owner_user_id,
          "suggestion": "填写 host"} for c in creds]))

    # ④ 未绑定任何渠道的启用告警规则
    linked = exists().where(AlertRuleChannel.rule_id == AlertRule.id)
    q = db.query(AlertRule).filter(AlertRule.enabled == True, ~linked)  # noqa: E712
    if platform:
        if team_ids is not None:
            q = q.filter(or_(AlertRule.team_id.is_(None), _in_teams(AlertRule.team_id, team_ids)))
    else:
        q = q.filter(_in_teams(AlertRule.team_id, team_ids or set()))
    rules = q.order_by(AlertRule.id).all()
    names = _team_names(db, [r.team_id for r in rules])
    items.append(_item(
        "alert_rules_without_channel", "未绑定任何通知渠道的启用告警规则",
        "为规则绑定通知渠道（否则只记录告警、不发送通知），或停用规则",
        [{"id": r.id, "name": r.name, "rule_type": r.rule_type, "team_id": r.team_id,
          "team_name": names.get(r.team_id), "suggestion": "绑定通知渠道"} for r in rules]))

    # ⑤ 没有当前版本的项目（仍依赖旧代码目录 / 旧借用字段，或代码里没有 crawlo.cfg 导致无法发布）
    q = db.query(Project).filter(Project.current_revision_id.is_(None),
                                 or_(Project.status.is_(None), Project.status != ProjectStatus.DELETED))
    cond = _in_teams(Project.team_id, team_ids)
    if cond is not None:
        q = q.filter(cond)
    projects = q.order_by(Project.id).all()
    names = _team_names(db, [p.team_id for p in projects])
    items.append(_item(
        "projects_without_revision", "没有当前版本的项目",
        "上传含 crawlo.cfg 的代码包或配置 Git 同步，并发布一个版本（运行将不再读旧代码目录）",
        [{"id": p.id, "name": p.name, "team_id": p.team_id, "team_name": names.get(p.team_id),
          "source_type": p.source_type or "upload", "suggestion": "上传代码包 / 同步 Git 并发布"} for p in projects]))

    # ⑥ 弱口令 / 必须改密的用户（只给计数）
    if platform:
        active = db.query(User).filter(User.status == UserStatus.ACTIVE)
        must_change = active.filter(User.must_change_password == True).count()  # noqa: E712
        weak = _weak_admin_count(db)
        items.append({
            "key": "user_passwords", "title": "弱口令 / 必须改密的用户", "platform_only": True,
            "suggestion": "提醒相关用户登录后修改密码；弱口令的管理员账号请立即改密",
            "count": must_change + weak,
            "must_change_password": must_change, "weak_password_admins": weak,
            "items": [],
        })

    return {"legacy_executors": bool(settings.LEGACY_EXECUTORS), "scope": "platform" if platform else "team",
            "team_ids": None if team_ids is None else sorted(team_ids),
            "total": sum(i["count"] for i in items), "items": items}


def _weak_admin_count(db) -> int:
    from app.core.security import verify_password

    admins = (db.query(User).filter(User.status == UserStatus.ACTIVE, User.is_superuser == True,  # noqa: E712
                                    User.password_hash.isnot(None))
              .order_by(User.id).limit(WEAK_CHECK_MAX_USERS).all())
    count = 0
    for u in admins:
        key = (u.id, u.password_hash)
        if key not in _WEAK_CACHE:
            candidates = sorted(set(WEAK_PASSWORDS) | {u.username, f"{u.username}123"})
            _WEAK_CACHE[key] = any(verify_password(pw, u.password_hash) for pw in candidates)
        count += 1 if _WEAK_CACHE[key] else 0
    return count


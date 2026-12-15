"""
权限码、团队角色预设与统一鉴权入口（V3 P1，docs/v3-refactor-plan.md 4.1 节）

- 权限码与角色预设写在代码里，不存数据库（旧的 role / permission 四张表本版只保留不读，下一版删除）。
- 平台管理员（user.is_superuser）隐含全部权限，可跨团队。
- 团队内四档角色：viewer < developer < maintainer < owner，每档包含上一档的全部权限。
- 鉴权只有一个入口：authorize(principal, perm, team_id)。
  team_id 为 None 表示"在任意一个团队里拥有该权限"（全局只读列表等）；platform:* 与 metrics:read
  是平台级权限，与团队无关，只有平台管理员拥有。
- 使用 API Token 时，有效权限 = 用户权限 ∩ token.scopes；token 限定了团队时只在该团队内有效，
  且不带任何平台级权限。
"""
from __future__ import annotations

import enum
from typing import Dict, FrozenSet, Iterable, Optional, Set

from fastapi import HTTPException, status


class TeamRole(str, enum.Enum):
    OWNER = "owner"
    MAINTAINER = "maintainer"
    DEVELOPER = "developer"
    VIEWER = "viewer"


ROLE_RANK = {TeamRole.VIEWER: 0, TeamRole.DEVELOPER: 1, TeamRole.MAINTAINER: 2, TeamRole.OWNER: 3}


class Perm:
    """权限码。团队级权限按"资源:动作"命名；平台级权限以 platform: 开头。"""

    # ---- 团队级 ----
    PROJECT_READ = "project:read"
    PROJECT_WRITE = "project:write"          # 新建 / 修改项目
    PROJECT_DELETE = "project:delete"
    SPIDER_READ = "spider:read"
    SPIDER_WRITE = "spider:write"            # 修改爬虫设置
    SPIDER_CREATE = "spider:create"
    SPIDER_DELETE = "spider:delete"
    CODE_READ = "code:read"                  # 文件树 / 文件内容 / Git 状态与分支
    CODE_WRITE = "code:write"                # 上传、克隆、在线编辑、Git 提交 / 推送 / 拉取 / 切分支
    TASK_READ = "task:read"
    TASK_RUN = "task:run"                    # 运行、停止、重试、暂停、恢复
    TASK_DELETE = "task:delete"
    SCHEDULE_READ = "schedule:read"
    SCHEDULE_WRITE = "schedule:write"        # 新建、修改、删除、启停、立即执行
    NODE_READ = "node:read"
    NODE_USE = "node:use"                    # 在节点 / 服务器上运行任务
    NODE_WRITE = "node:write"                # 管理团队自有服务器（预留，P5 落地）
    CREDENTIAL_READ = "credential:read"
    CREDENTIAL_USE = "credential:use"
    CREDENTIAL_WRITE = "credential:write"    # 团队凭据（预留，凭据归属团队后落地）
    ALERT_READ = "alert:read"
    ALERT_WRITE = "alert:write"              # 确认告警；团队告警规则（预留）
    TEAM_READ = "team:read"
    TEAM_MEMBERS = "team:members"            # 管理成员
    TEAM_WRITE = "team:write"                # 修改 / 归档团队本身
    AUDIT_READ = "audit:read"

    # ---- 平台级（只有平台管理员） ----
    PLATFORM_USERS = "platform:users"              # 用户管理、审批注册、登录日志全量
    PLATFORM_TEAMS = "platform:teams"              # 新建团队、查看全部团队
    PLATFORM_NODES = "platform:nodes"              # 节点、服务器、Agent 部署；看全部团队的服务器
    PLATFORM_ALERTS = "platform:alerts"            # 平台级告警规则与通知渠道
    PLATFORM_CREDENTIALS = "platform:credentials"  # 平台级 Git 凭据 / 集群连接的维护与引用
    PLATFORM_TOKENS = "platform:tokens"            # 查看 / 吊销全部 API Token
    PLATFORM_SYSTEM = "platform:system"            # 健康详情、本地执行 / 本机服务器、升级待办（全平台）
    METRICS_READ = "metrics:read"                  # /metrics（Prometheus 抓取）


VIEWER_PERMS: FrozenSet[str] = frozenset({
    Perm.PROJECT_READ, Perm.SPIDER_READ, Perm.CODE_READ, Perm.TASK_READ, Perm.SCHEDULE_READ,
    Perm.NODE_READ, Perm.CREDENTIAL_READ, Perm.ALERT_READ, Perm.TEAM_READ,
})
DEVELOPER_PERMS: FrozenSet[str] = VIEWER_PERMS | {
    Perm.SPIDER_WRITE, Perm.CODE_WRITE, Perm.TASK_RUN, Perm.SCHEDULE_WRITE,
    Perm.NODE_USE, Perm.CREDENTIAL_USE,
}
MAINTAINER_PERMS: FrozenSet[str] = DEVELOPER_PERMS | {
    Perm.PROJECT_WRITE, Perm.PROJECT_DELETE, Perm.SPIDER_CREATE, Perm.SPIDER_DELETE,
    Perm.TASK_DELETE, Perm.ALERT_WRITE, Perm.CREDENTIAL_WRITE, Perm.TEAM_MEMBERS, Perm.AUDIT_READ,
}
OWNER_PERMS: FrozenSet[str] = MAINTAINER_PERMS | {Perm.TEAM_WRITE, Perm.NODE_WRITE}

ROLE_PERMISSIONS: Dict[TeamRole, FrozenSet[str]] = {
    TeamRole.VIEWER: VIEWER_PERMS,
    TeamRole.DEVELOPER: DEVELOPER_PERMS,
    TeamRole.MAINTAINER: MAINTAINER_PERMS,
    TeamRole.OWNER: OWNER_PERMS,
}

TEAM_PERMISSIONS: FrozenSet[str] = OWNER_PERMS
PLATFORM_PERMISSIONS: FrozenSet[str] = frozenset({
    Perm.PLATFORM_USERS, Perm.PLATFORM_TEAMS, Perm.PLATFORM_NODES, Perm.PLATFORM_ALERTS,
    Perm.PLATFORM_CREDENTIALS, Perm.PLATFORM_TOKENS, Perm.PLATFORM_SYSTEM, Perm.METRICS_READ,
})
ALL_PERMISSIONS: FrozenSet[str] = TEAM_PERMISSIONS | PLATFORM_PERMISSIONS

PERMISSION_LABELS = {
    Perm.PROJECT_READ: "查看项目", Perm.PROJECT_WRITE: "新建 / 修改项目", Perm.PROJECT_DELETE: "删除项目",
    Perm.SPIDER_READ: "查看爬虫", Perm.SPIDER_WRITE: "修改爬虫设置", Perm.SPIDER_CREATE: "新建爬虫",
    Perm.SPIDER_DELETE: "删除爬虫", Perm.CODE_READ: "查看代码", Perm.CODE_WRITE: "上传 / 同步 / 编辑代码",
    Perm.TASK_READ: "查看任务", Perm.TASK_RUN: "运行 / 停止 / 重试任务", Perm.TASK_DELETE: "删除任务",
    Perm.SCHEDULE_READ: "查看调度", Perm.SCHEDULE_WRITE: "管理调度", Perm.NODE_READ: "查看节点",
    Perm.NODE_USE: "使用节点运行任务", Perm.NODE_WRITE: "管理团队自有服务器",
    Perm.CREDENTIAL_READ: "查看凭据", Perm.CREDENTIAL_USE: "使用凭据", Perm.CREDENTIAL_WRITE: "管理凭据",
    Perm.ALERT_READ: "查看告警", Perm.ALERT_WRITE: "处理告警", Perm.TEAM_READ: "查看团队",
    Perm.TEAM_MEMBERS: "管理成员", Perm.TEAM_WRITE: "管理团队", Perm.AUDIT_READ: "查看审计",
    Perm.PLATFORM_USERS: "平台：用户管理", Perm.PLATFORM_TEAMS: "平台：团队管理",
    Perm.PLATFORM_NODES: "平台：节点与服务器", Perm.PLATFORM_ALERTS: "平台：告警规则与渠道",
    Perm.PLATFORM_CREDENTIALS: "平台：共享凭据", Perm.PLATFORM_TOKENS: "平台：API Token",
    Perm.PLATFORM_SYSTEM: "平台：系统", Perm.METRICS_READ: "Prometheus 指标",
}


def is_platform_perm(perm: str) -> bool:
    return perm in PLATFORM_PERMISSIONS


# ==================== 接口权限声明（V3 P5，计划 6.1"权限码落到每个接口"） ====================

PUBLIC = "public"                # 不需要登录（登录、注册、公开配置、Agent 安装脚本下载）
AUTHENTICATED = "authenticated"  # 登录即可：本人资源 / 只读目录；或按资源归属在函数内再判团队权限
AGENT_TOKEN = "agent"            # Agent 令牌鉴权（/api/agent/v1/*、旧 /nodes/agent/*），不走用户鉴权
ROUTE_MARKERS: FrozenSet[str] = frozenset({PUBLIC, AUTHENTICATED, AGENT_TOKEN})
ROUTE_PERM_ATTR = "__crawlopilot_perm__"


def requires(*perms: str, note: Optional[str] = None):
    """声明接口检查的权限码（与 @audit_action 风格一致，只在 endpoint 上留标记，不改变行为）。

    - 实际校验仍由依赖（``Depends(require(Perm.X))``）或 core.access 的 get_*_for_user /
      ensure_team_permission / authorize 完成；
    - perms 列出该接口**可能检查**的全部权限码（如"团队凭据需要 credential:write，平台凭据需要
      platform:credentials"两个都写）；只需登录的写 AUTHENTICATED，公开接口写 PUBLIC，
      Agent 协议写 AGENT_TOKEN；
    - tests/test_permission_coverage.py 枚举全部 /api 路由，要求每个都有声明，并核对声明与依赖 /
      源码中引用的权限码一致。"""
    if not perms:
        raise ValueError("requires() 至少需要一个权限码或标记")
    for p in perms:
        if p not in ALL_PERMISSIONS and p not in ROUTE_MARKERS:
            raise ValueError(f"未知的权限码：{p}")
    if PUBLIC in perms and AGENT_TOKEN in perms:
        raise ValueError("PUBLIC 与 AGENT_TOKEN 不能同时声明")

    def deco(fn):
        setattr(fn, ROUTE_PERM_ATTR, {"perms": tuple(perms), "note": note})
        return fn
    return deco


def endpoint_perms(endpoint) -> Optional[dict]:
    return getattr(endpoint, ROUTE_PERM_ATTR, None) if endpoint is not None else None


def role_permissions(role) -> FrozenSet[str]:
    try:
        return ROLE_PERMISSIONS[TeamRole(role)]
    except ValueError:
        return frozenset()


# ==================== API Token 作用域 ====================

def normalize_scopes(scopes: Optional[Iterable[str]]) -> list:
    """校验并规范化 token 作用域：只接受已知权限码或"资源:*"通配；空列表表示不限（等同于用户权限）。

    非法值抛 ValueError。"""
    result = []
    groups = {p.split(":", 1)[0] for p in ALL_PERMISSIONS}
    for raw in scopes or []:
        s = (raw or "").strip()
        if not s:
            continue
        if s in ALL_PERMISSIONS:
            pass
        elif s.endswith(":*") and s[:-2] in groups:
            pass
        else:
            raise ValueError(f"未知的权限范围：{s}")
        if s not in result:
            result.append(s)
    return result


def scope_allows(scopes: Optional[FrozenSet[str]], perm: str) -> bool:
    """scopes 为 None 表示不限"""
    if scopes is None:
        return True
    return perm in scopes or f"{perm.split(':', 1)[0]}:*" in scopes


# ==================== 主体 ====================

class Principal:
    """一次请求的认证主体：用户本人（JWT）或用户的 API Token。

    未定义的属性委托给 user（current_user.id / .username / .email 等写法保持可用）；
    需要修改用户本身时请显式使用 principal.user。"""

    def __init__(self, user, *, token=None, db=None, audit_state: Optional[dict] = None):
        self.user = user
        self.token = token
        self.db = db
        self.audit_state = audit_state if audit_state is not None else {}
        scopes = list(getattr(token, "scopes", None) or []) if token is not None else []
        self.scopes: Optional[FrozenSet[str]] = frozenset(scopes) if (token is not None and scopes) else None
        self.token_team_id: Optional[int] = getattr(token, "team_id", None) if token is not None else None
        self._memberships: Optional[Dict[int, TeamRole]] = None

    # ---- 基本信息 ----
    @property
    def actor_type(self) -> str:
        return "api_token" if self.token is not None else "user"

    @property
    def token_id(self) -> Optional[int]:
        return getattr(self.token, "id", None)

    @property
    def is_superuser(self) -> bool:
        """平台管理员。限定团队的 token 不带平台权限，视为非管理员。"""
        return bool(getattr(self.user, "is_superuser", False)) and self.token_team_id is None

    def __getattr__(self, name):
        # 只有在常规属性查找失败时才会调用
        if name.startswith("_") or name in ("user",):
            raise AttributeError(name)
        return getattr(self.user, name)

    # ---- 成员关系 ----
    @property
    def memberships(self) -> Dict[int, TeamRole]:
        """{team_id: TeamRole}，不含已归档团队"""
        if self._memberships is None:
            self._memberships = load_memberships(self.db, self.user.id) if self.db is not None else {}
        return self._memberships

    def team_role(self, team_id: Optional[int]) -> Optional[TeamRole]:
        if team_id is None:
            return None
        return self.memberships.get(int(team_id))

    def permissions(self, team_id: Optional[int]) -> FrozenSet[str]:
        """在指定团队内的有效权限（已与 token 作用域求交）"""
        if self.token_team_id is not None and (team_id is None or int(team_id) != int(self.token_team_id)):
            return frozenset()
        if getattr(self.user, "is_superuser", False):
            base = TEAM_PERMISSIONS
        else:
            role = self.team_role(team_id)
            base = ROLE_PERMISSIONS.get(role, frozenset()) if role else frozenset()
        return frozenset(p for p in base if scope_allows(self.scopes, p))

    def platform_permissions(self) -> FrozenSet[str]:
        if not self.is_superuser:
            return frozenset()
        return frozenset(p for p in PLATFORM_PERMISSIONS if scope_allows(self.scopes, p))

    def has(self, perm: str, team_id: Optional[int] = None) -> bool:
        if is_platform_perm(perm):
            return perm in self.platform_permissions()
        if team_id is not None:
            return perm in self.permissions(team_id)
        # 任意团队
        if getattr(self.user, "is_superuser", False) and self.token_team_id is None:
            return scope_allows(self.scopes, perm)
        return any(perm in self.permissions(tid) for tid in self.memberships)

    def team_ids_with(self, perm: str) -> Optional[Set[int]]:
        """拥有 perm 的团队集合；None 表示全部团队（平台管理员）"""
        if getattr(self.user, "is_superuser", False) and self.token_team_id is None:
            return None if scope_allows(self.scopes, perm) else set()
        candidates = self.memberships.keys()
        if getattr(self.user, "is_superuser", False) and self.token_team_id is not None:
            candidates = [self.token_team_id]
        return {tid for tid in candidates if perm in self.permissions(tid)}


def load_memberships(db, user_id) -> Dict[int, TeamRole]:
    from app.models import Team, TeamMember

    rows = (
        db.query(TeamMember.team_id, TeamMember.role)
        .join(Team, Team.id == TeamMember.team_id)
        .filter(TeamMember.user_id == user_id, Team.archived_at.is_(None))
        .all()
    )
    result = {}
    for team_id, role in rows:
        try:
            result[int(team_id)] = TeamRole(role)
        except ValueError:
            continue
    return result


def as_principal(obj, db=None) -> Principal:
    """接受 Principal 或 User（服务层、旧代码），统一成 Principal"""
    if isinstance(obj, Principal):
        if obj.db is None and db is not None:
            obj.db = db
        return obj
    return Principal(obj, db=db)


# ==================== 统一鉴权入口 ====================

def mark_denied(principal: Optional[Principal], perm: str, team_id=None, resource=None) -> None:
    """记下这次拒绝，由审计中间件写一条 result=denied 的记录"""
    if principal is None:
        return
    principal.audit_state["denied"] = {
        "perm": perm,
        "team_id": team_id,
        "resource": resource,
    }


def authorize(principal: Principal, perm: str, team_id: Optional[int] = None, *,
              not_found: Optional[str] = None, resource=None) -> None:
    """统一鉴权入口：没有权限时抛 HTTPException。

    - not_found 不为空：按 ID 取资源的场景，任何无权都返回 404（与不存在不可区分，不泄露存在性），
      但调用方应在确认"能看见"之后再用 403 区分"能看不能改"，见 core.access。
    - 否则返回 403。"""
    if principal.has(perm, team_id):
        return
    mark_denied(principal, perm, team_id, resource)
    if not_found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"没有权限（需要 {perm}）")

from app.core.database import Base
from sqlalchemy import Column, BigInteger, String, Text, DateTime, Enum, Boolean, ForeignKey, JSON, DECIMAL, Integer, UniqueConstraint, Float, Index, false, true
from sqlalchemy.orm import relationship, validates
from datetime import datetime
from app.core.time_utils import cn_now
from app.core.permissions import TeamRole
import enum


def _enum_values(e):
    return [x.value for x in e]


class UserStatus(str, enum.Enum):
    ACTIVE = "active"
    DISABLED = "disabled"
    PENDING = "pending"     # 自助注册，等待管理员审批


class User(Base):
    __tablename__ = "user"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    email = Column(String(128), unique=True, nullable=True, index=True)  # 邮箱可选
    # 外部身份源（SSO，V3 只预留）的用户没有本地密码
    password_hash = Column(String(256), nullable=True)
    full_name = Column(String(128))
    # V3 P1：账号状态以 status 为准。is_active 是兼容列（P0 代码读它），保留一个版本，
    # 由下面的 @validates 与 status 同步写入；代码不要再读 is_active。
    status = Column(Enum(UserStatus, values_callable=_enum_values, name="userstatus"),
                    nullable=False, default=UserStatus.ACTIVE, server_default=UserStatus.ACTIVE.value)
    is_active = Column(Boolean, default=True)
    is_superuser = Column(Boolean, nullable=False, default=False, server_default=false())
    # JWT 里的 ver 必须等于它；改密 / 登出 / 禁用 / 重置密码时加一，旧 token 全部失效
    token_version = Column(Integer, nullable=False, default=0, server_default="0")
    must_change_password = Column(Boolean, nullable=False, default=False, server_default=false())
    password_changed_at = Column(DateTime)
    last_login_at = Column(DateTime)
    failed_login_count = Column(Integer, nullable=False, default=0, server_default="0")
    locked_until = Column(DateTime)
    auth_provider = Column(String(32), nullable=False, default="local", server_default="local")
    external_id = Column(String(128))
    # 个人 Git 凭据（Fernet 加密的 JSON：auth_type/username/password/ssh_key/passphrase/default_branch）
    git_credentials = Column(Text)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    # Relationships
    teams = relationship("TeamMember", back_populates="user", foreign_keys="TeamMember.user_id")
    # 旧角色表（V3 P1 起不再读取，下一版删除）
    roles = relationship("Role", secondary="user_role", back_populates="users")

    @validates("status")
    def _sync_is_active(self, key, value):
        value = UserStatus(value)
        self.is_active = value == UserStatus.ACTIVE
        return value

    @property
    def is_enabled(self) -> bool:
        return self.status == UserStatus.ACTIVE


class LoginLog(Base):
    """登录日志：记录用户、IP、时间与结果"""

    __tablename__ = "login_log"
    __table_args__ = (
        Index("ix_login_log_user_id_login_at", "user_id", "login_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=True, index=True)
    username = Column(String(64), nullable=False, index=True)
    ip = Column(String(64))
    user_agent = Column(String(256))
    success = Column(Boolean, default=True)
    detail = Column(String(128))  # 失败原因（成功为空）
    method = Column(String(16))          # password / api_token
    failure_code = Column(String(32))    # bad_credentials / disabled / pending / locked / ...
    token_id = Column(BigInteger)
    login_at = Column(DateTime, default=cn_now, index=True)


def slugify(name) -> str:
    """团队 slug：只保留 ASCII 字母数字，其余字符折叠为连字符"""
    import re
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:48]


def default_team_slug(name) -> str:
    """未显式给出 slug 时的默认值：名称 slug + 随机后缀（保证唯一；接口层会优先尝试不带后缀的值）"""
    import secrets
    base = slugify(name) or "team"
    return f"{base}-{secrets.token_hex(3)}"


class Team(Base):
    __tablename__ = "team"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_team_slug"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), unique=True, nullable=False)
    slug = Column(String(64), nullable=False, default=lambda ctx: default_team_slug(
        ctx.get_current_parameters().get("name")))
    description = Column(Text)
    created_by = Column(BigInteger, ForeignKey("user.id", name="fk_team_created_by"), nullable=True)
    archived_at = Column(DateTime)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    # Relationships
    members = relationship("TeamMember", back_populates="team")
    projects = relationship("Project", back_populates="team")


class TeamMember(Base):
    __tablename__ = "team_member"
    __table_args__ = (
        UniqueConstraint("team_id", "user_id", name="uq_team_member_team_user"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("user.id"), nullable=False)
    team_id = Column(BigInteger, ForeignKey("team.id"), nullable=False)
    role = Column(Enum(TeamRole, values_callable=_enum_values, name="teamrole"),
                  nullable=False, default=TeamRole.VIEWER)
    invited_by = Column(BigInteger, ForeignKey("user.id", name="fk_team_member_invited_by"), nullable=True)
    joined_at = Column(DateTime, default=cn_now)

    # Relationships
    user = relationship("User", back_populates="teams", foreign_keys=[user_id])
    team = relationship("Team", back_populates="members")


class ApiToken(Base):
    """个人 API Token：明文只在创建时返回一次（cpt_<prefix>_<secret>），库里只存 SHA-256"""

    __tablename__ = "api_token"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("user.id", name="fk_api_token_user_id"), nullable=False, index=True)
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_api_token_team_id"), nullable=True)
    name = Column(String(128), nullable=False)
    prefix = Column(String(16), nullable=False, unique=True, index=True)
    token_hash = Column(String(128), nullable=False)
    scopes = Column(JSON)                 # 权限码列表；空表示与用户权限相同
    expires_at = Column(DateTime)
    last_used_at = Column(DateTime)
    last_used_ip = Column(String(64))
    revoked_at = Column(DateTime)
    created_at = Column(DateTime, default=cn_now)

    user = relationship("User")


# ---- 旧的角色 / 权限表：V3 P1 起代码不再读写（迁移 p1_accounts 据此回填 is_superuser 与团队角色），下一版删除 ----

class Role(Base):
    __tablename__ = "role"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(64), unique=True, nullable=False)
    description = Column(Text)
    created_at = Column(DateTime, default=cn_now)

    # Relationships
    users = relationship("User", secondary="user_role", back_populates="roles")
    permissions = relationship("Permission", secondary="role_permission")


class UserRole(Base):
    __tablename__ = "user_role"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("user.id"), nullable=False)
    role_id = Column(BigInteger, ForeignKey("role.id"), nullable=False)


class RolePermission(Base):
    __tablename__ = "role_permission"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    role_id = Column(BigInteger, ForeignKey("role.id"), nullable=False)
    permission_id = Column(BigInteger, ForeignKey("permission.id"), nullable=False)


class Permission(Base):
    __tablename__ = "permission"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    code = Column(String(128), unique=True, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    description = Column(Text)


class ProjectStatus(str, enum.Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class Project(Base):
    """项目 = 一个 Crawlo 代码源（V3 P3，计划 4.2）。

    代码源可以是 Git 仓库（git_url / git_ref / git_credential_id / subdir）或上传的代码包；
    版本是不可变的 code_revision，current_revision_id 是"发布"指针（回滚 = 指回旧版本）。
    """
    __tablename__ = "project"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False, index=True)
    team_id = Column(BigInteger, ForeignKey("team.id"), nullable=False)
    description = Column(Text)
    git_url = Column(String(512))
    # ---- V3 P3：代码源 ----
    source_type = Column(String(16), nullable=False, default="upload", server_default="upload")  # git | upload
    git_ref = Column(String(128), nullable=False, default="main", server_default="main")  # 分支 / tag / commit
    git_credential_id = Column(BigInteger, ForeignKey("git_credential.id", name="fk_project_git_credential_id"),
                               nullable=True, index=True)
    subdir = Column(String(512), nullable=True)  # crawlo.cfg 所在子目录（空 = 仓库根）
    auto_sync = Column(Boolean, nullable=False, default=False, server_default=false())
    current_revision_id = Column(BigInteger, ForeignKey("code_revision.id", name="fk_project_current_revision_id"),
                                 nullable=True)
    # V3 P3：项目级默认运行参数（四层合并的第一层）；值为 None 表示删除下层同名键
    default_settings = Column(JSON, nullable=True)
    default_env = Column(JSON, nullable=True)
    # V3 P4：项目级默认运行环境（爬虫级覆盖；见 services/runtime_config.py）
    runtime = Column(JSON, nullable=True)
    status = Column(Enum(ProjectStatus), default=ProjectStatus.ACTIVE)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    # Relationships
    team = relationship("Team", back_populates="projects")
    schedules = relationship("Schedule", back_populates="project")
    spiders = relationship("Spider", back_populates="project")


class GitCredential(Base):
    """Git 凭据（V3 P3 合并为单表）：platform（平台共享，管理员维护）/ team（团队）/ personal（个人）。

    host 为凭据允许使用的主机；为空表示仅管理员可用。旧共享凭据默认 scope=platform。
    """
    __tablename__ = "git_credential"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), unique=True, nullable=False, index=True)
    description = Column(String(512))
    auth_type = Column(String(32), nullable=False, default="password")  # password 或 ssh
    username = Column(String(128))           # Git 用户名（明文，用于展示/拼装 URL）
    password = Column(Text)                  # Git 密码/Token（Fernet 加密）
    ssh_key = Column(Text)                   # SSH 私钥（Fernet 加密）
    passphrase = Column(Text)                # SSH 私钥密码（Fernet 加密）
    default_branch = Column(String(128))     # 默认分支（可选，仅作创建时建议值）
    # V3 P3：作用域与归属
    scope = Column(String(16), nullable=False, default="platform", server_default="platform")  # personal|team|platform
    owner_user_id = Column(BigInteger, ForeignKey("user.id", name="fk_git_credential_owner_user_id"), nullable=True)
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_git_credential_team_id"), nullable=True)
    host = Column(String(256), nullable=True)  # 允许使用的主机（小写）；空 = 仅管理员可用
    is_active = Column(Boolean, default=True)
    created_by = Column(BigInteger, ForeignKey("user.id"))
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    # Relationships
    creator = relationship("User", foreign_keys=[created_by])
    owner = relationship("User", foreign_keys=[owner_user_id])


class Secret(Base):
    """运行参数密钥（V3 P3，计划 4.2）：Fernet 加密存储，只写不读；env 中用 ``secret:<name>`` 引用。

    project_id 为空 = 团队级；同一作用域内 name 唯一（应用层校验；数据库唯一约束含可空 project_id）。
    """
    __tablename__ = "secret"
    __table_args__ = (
        UniqueConstraint("team_id", "project_id", "name", name="uq_secret_scope_name"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_secret_team_id"), nullable=False)
    project_id = Column(BigInteger, ForeignKey("project.id", name="fk_secret_project_id"), nullable=True)
    name = Column(String(128), nullable=False)
    value_enc = Column(Text, nullable=False)
    description = Column(String(512), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default=true())
    created_by = Column(BigInteger, ForeignKey("user.id", name="fk_secret_created_by"), nullable=True)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)


class ClusterConnection(Base):
    """分布式运行的集群 Redis 连接（V3 P4，计划 4.3 / 6.3）。

    team_id 为空 = 平台级（仅平台管理员维护与使用）；redis_url_enc 使用 core.crypto Fernet 加密存放，
    接口只返回脱敏信息（是否已设置、主机与端口），绝不回显明文或密文。
    """
    __tablename__ = "cluster_connection"
    __table_args__ = (
        UniqueConstraint("team_id", "name", name="uq_cluster_connection_team_name"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_cluster_connection_team_id"), nullable=True)
    name = Column(String(128), nullable=False)
    redis_url_enc = Column(Text, nullable=False)
    description = Column(String(512), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default=true())
    created_by = Column(BigInteger, ForeignKey("user.id", name="fk_cluster_connection_created_by"), nullable=True)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)


class SpiderType(str, enum.Enum):
    CRAWLO = "crawlo"              # Crawlo 框架(主打)
    SCRAPY = "scrapy"              # Scrapy 框架
    SELENIUM = "selenium"          # Selenium
    PLAYWRIGHT = "playwright"      # Playwright
    REQUESTS = "requests"          # Requests
    CUSTOM = "custom"              # 自定义


class SpiderStatus(str, enum.Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    ERROR = "error"


class Spider(Base):
    __tablename__ = "spider"
    
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False, index=True)
    project_id = Column(BigInteger, ForeignKey("project.id"), nullable=False)
    # 冗余归属（V3 P1）：等于 project.team_id，随项目写入；鉴权仍以项目为准
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_spider_team_id"), nullable=True, index=True)
    description = Column(Text)
    spider_type = Column(Enum(SpiderType, values_callable=lambda e: [x.value for x in e]), default=SpiderType.SCRAPY)
    status = Column(Enum(SpiderStatus), default=SpiderStatus.DRAFT)
    
    # Git相关
    git_url = Column(String(512))  # Git仓库地址
    git_auth_type = Column(String(32), default="password")  # password 或 ssh
    git_username = Column(String(128))  # Git用户名
    git_password = Column(String(256))  # Git密码/Token
    git_ssh_key = Column(Text)  # SSH私钥
    git_passphrase = Column(String(256))  # SSH私钥密码
    git_branch = Column(String(128), default="main")  # 分支
    # 引用的共享 Git 凭据（团队机器人凭据）；设置后 git ops 优先使用凭据池中的凭据
    git_credential_id = Column(BigInteger, ForeignKey("git_credential.id"), nullable=True)
    
    # 代码相关
    code_path = Column(String(512))  # 代码目录路径
    # entry_file / spider_name 保留列不删（兼容旧执行器与旧脚本入口）；爬虫名统一用 name
    entry_file = Column(String(256))  # 入口文件 (如 run.py)
    spider_name = Column(String(128))  # 旧字段：兼容保留，新代码不写
    # ---- V3 P3：由版本静态发现/手工登记 ----
    module = Column(String(256), nullable=True)       # 如 hello_crawlo.spiders.hello
    class_name = Column(String(128), nullable=True)   # 如 HelloSpider
    missing = Column(Boolean, nullable=False, default=False, server_default=false())  # 当前版本中已找不到
    enabled = Column(Boolean, nullable=False, default=True, server_default=true())
    
    # 配置
    config = Column(JSON)  # 爬虫配置（只读；timeout_seconds 已迁出到 timeout_seconds 列）
    schedule_config = Column(JSON)  # 调度配置（旧字段，只读兼容）
    max_concurrent = Column(Integer, default=1)  # 爬虫级并发上限（0=不限，默认 1）
    # V3 P3：爬虫级默认运行参数（四层合并的第二层）
    default_args = Column(JSON, nullable=True)      # 爬虫参数默认值（-a）
    default_settings = Column(JSON, nullable=True)  # Crawlo 设置默认值（-s）
    default_env = Column(JSON, nullable=True)       # 环境变量默认值
    timeout_seconds = Column(Integer, nullable=True)  # 爬虫默认超时（秒，0=不限；空=未配置）
    retry_policy = Column(JSON, nullable=True)      # P4 重试策略（预留列）
    # ---- V3 P4：运行环境与断点续爬（计划 5.4 / 5.7） ----
    runtime = Column(JSON, nullable=True)  # 爬虫级运行环境，覆盖项目级同名字段
    checkpoint_enabled = Column(Boolean, nullable=False, default=False, server_default=false())
    checkpoint_keep_runs = Column(Integer, nullable=False, default=5, server_default="5")
    
    # 统计
    last_run_at = Column(DateTime)
    last_run_status = Column(String(32))
    # 累加计数列已停止写入（多实例下会计错），读接口从运行表聚合（services/run_counts.py）；列保留到 3.1 删除
    run_count = Column(Integer, default=0)
    success_count = Column(Integer, default=0)
    error_count = Column(Integer, default=0)
    
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)
    
    # Relationships
    project = relationship("Project", back_populates="spiders")
    task_instances = relationship("TaskInstance", back_populates="spider")
    git_credential = relationship("GitCredential")


class ScheduleType(str, enum.Enum):
    CRON = "cron"
    INTERVAL = "interval"
    ONCE = "once"
    DEPENDENCY = "dependency"


class Schedule(Base):
    __tablename__ = "schedule"
    __table_args__ = (
        Index("ix_schedule_next_fire_at", "next_fire_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128))  # 调度名称（可空，默认"爬虫名-周期"）
    project_id = Column(BigInteger, ForeignKey("project.id"), nullable=False)
    # 冗余归属（V3 P1）：等于 project.team_id
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_schedule_team_id"), nullable=True, index=True)
    spider_id = Column(BigInteger, ForeignKey("spider.id"), nullable=True)  # 存量未匹配行可能为 NULL（已禁用）
    spider_name = Column(String(128), nullable=False)
    node_id = Column(BigInteger, ForeignKey("node.id"), nullable=True)
    # V3 P2：运行目标（与 run.target 同格式：{"server_id": n} | {"labels": {...}} | {"any": true}）。
    # 非空时触发创建 Agent v1 运行（不经旧执行器）；为空时沿用 node_id（旧执行器 / 本地）
    target = Column(JSON, nullable=True)
    # 目标服务器（展示与筛选用）：target 指定服务器时等于其 server_id；旧数据经 node.server_id 回填
    server_id = Column(BigInteger, ForeignKey("server.id", name="fk_schedule_server_id"), nullable=True, index=True)
    schedule_type = Column(Enum(ScheduleType), nullable=False)
    cron_expr = Column(String(64))
    interval_seconds = Column(Integer)
    run_at = Column(DateTime)  # once 触发时间
    timezone = Column(String(64), default="Asia/Shanghai")
    priority = Column(Integer, default=5)
    max_concurrency = Column(Integer, default=1)  # 已废弃（保留列）；重叠由 overlap_policy 控制
    timeout_seconds = Column(Integer, default=3600)
    # V3 P4 分布式调度：mode=standalone|distributed；worker_count 可空（存量回填 1）
    mode = Column(String(16), nullable=False, default="standalone", server_default="standalone")
    worker_count = Column(Integer, nullable=True, default=1)
    # ---- V3 P4：调度引擎（计划 4.3 / 5.5） ----
    overlap_policy = Column(String(16), nullable=False, default="skip", server_default="skip")  # skip|queue|allow
    misfire_policy = Column(String(16), nullable=False, default="skip", server_default="skip")  # skip|run_once
    misfire_grace_seconds = Column(Integer, nullable=False, default=3600, server_default="3600")
    # 间隔调度的相位锚点（UTC naive）；回填自 created_at（北京时间转 UTC）
    anchor_at = Column(DateTime, nullable=True)
    # 下次触发时刻（UTC naive，唯一事实来源）；next_run_time 仅作为兼容列同步为北京时间 naive
    next_fire_at = Column(DateTime, nullable=True)
    revision_policy = Column(String(16), nullable=False, default="follow_current",
                             server_default="follow_current")  # follow_current|pinned
    pinned_revision_id = Column(BigInteger, ForeignKey("code_revision.id", name="fk_schedule_pinned_revision_id"),
                                nullable=True)
    retry_strategy = Column(JSON)  # 旧字段：只读兼容（args / 旧 env / settings / spider_args）
    # V3 P3：调度级参数覆盖（四层合并的第三层）
    spider_args = Column(JSON, nullable=True)
    settings = Column(JSON, nullable=True)
    env = Column(JSON, nullable=True)
    enabled = Column(Boolean, default=True)
    # V3 P5：调度进程自动暂停的原因（目标指向旧节点 / 没有 Agent v1 的服务器，且 LEGACY_EXECUTORS 关闭）。
    # 非空表示"因无 Agent 被暂停"，列入 GET /governance/todos；重新启用（或改目标后启用）时清空
    paused_reason = Column(String(255), nullable=True)
    paused_at = Column(DateTime, nullable=True)
    next_run_time = Column(DateTime)
    last_run_at = Column(DateTime)
    last_run_status = Column(String(32))
    last_run_task_id = Column(BigInteger)
    # 累加计数列已停止写入（多实例下会计错），读接口从运行表聚合（services/run_counts.py）；列保留到 3.1 删除
    run_count = Column(Integer, default=0)
    success_count = Column(Integer, default=0)
    fail_count = Column(Integer, default=0)
    description = Column(Text)
    created_by = Column(BigInteger, ForeignKey("user.id"))
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)
    deleted_at = Column(DateTime, nullable=True)  # B3：软删除，非空表示已删除
    
    # Relationships
    project = relationship("Project", back_populates="schedules")
    spider = relationship("Spider")
    node = relationship("Node")
    task_instances = relationship("TaskInstance", back_populates="schedule")


class TaskStatus(str, enum.Enum):
    """运行状态（V3 P1：值沿用旧枚举，只新增 STOPPING / LOST）。

    与计划 5.1 状态机的对应关系见 app/services/run_state.py 顶部的映射表：
    PENDING≈QUEUED（claimed_at 非空时≈PREPARING）、SUCCESS≈SUCCEEDED，其余同名。
    """
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"  # 暂停状态
    STOPPING = "stopping"  # V3 P1：已请求停止，等待执行器确认（宽限期后由 reaper 收敛）
    SUCCESS = "success"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"  # 手动取消
    LOST = "lost"  # V3 P1：失联（心跳超期，只由 reaper 写入）


class DeployMode(str, enum.Enum):
    """任务部署模式：控制面将爬虫代码发送到何处执行。"""
    LOCAL = "local"
    SSH = "ssh"
    DOCKER = "docker"
    AGENT = "agent"

    @classmethod
    def from_connect_type(cls, connect_type: str | None) -> "DeployMode":
        """根据 Node.connect_type 映射到默认 DeployMode。"""
        mapping = {"docker": cls.DOCKER, "ssh": cls.SSH, "agent": cls.AGENT}
        if connect_type and connect_type in mapping:
            return mapping[connect_type]
        return cls.LOCAL


class TaskInstance(Base):
    """一次运行（V3 计划 4.3 的 `run`）。

    P1 原地演进：表名仍为 task_instance，模型层提供别名 `Run = TaskInstance`；
    下一阶段改表名为 run（ID 沿用）。
    """
    __tablename__ = "task_instance"
    __table_args__ = (
        # 调度触发幂等：同一调度、同一计划触发时间、同一次尝试最多一个运行。
        # schedule_id / scheduled_for 为 NULL（手动运行、run-now）时不受约束（MySQL / SQLite 都允许多个 NULL）
        UniqueConstraint("schedule_id", "scheduled_for", "attempt", name="uq_run_schedule_slot"),
        Index("ix_task_instance_team_created", "team_id", "created_at"),
        Index("ix_task_instance_status", "status"),
        Index("ix_task_instance_spider_created", "spider_id", "created_at"),
        Index("ix_task_instance_created_at", "created_at"),  # V3 P5：仪表盘跨团队按时间窗口统计
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    # ---- 归属 ----
    team_id = Column(BigInteger, nullable=True)  # 从 spider → project 回填（账号组按团队鉴权用）
    project_id = Column(BigInteger, nullable=True)
    schedule_id = Column(BigInteger, ForeignKey("schedule.id"), nullable=True)
    spider_id = Column(BigInteger, ForeignKey("spider.id"), nullable=True)
    node_id = Column(BigInteger, ForeignKey("node.id"), nullable=True)  # 部署目标节点（旧执行面）
    # V3 P2：执行该运行的服务器（Agent 协议 v1）。创建时指定 = 只能由该服务器领取；空 = 领取时回填
    server_id = Column(BigInteger, ForeignKey("server.id", name="fk_task_instance_server_id"), nullable=True, index=True)
    # V3 P2：创建时的目标（{"server_id": n} | {"labels": {...}} | {"any": true}；旧 node 目标为空）。
    # 领取规则见 services/agent_v1.candidate_filter / target_matches
    target = Column(JSON, nullable=True)
    # 服务器名称快照：服务器删除后外键置空，列表与详情仍能显示运行在哪台机器上（N6）
    server_name = Column(String(128), nullable=True)
    spider_name = Column(String(128), nullable=True)
    # ---- 来源 ----
    trigger = Column(String(16), nullable=False, default="manual", server_default="manual")  # manual|schedule|api|retry|resume
    triggered_by = Column(BigInteger, nullable=True)  # 发起人 user.id（调度触发为调度创建人）
    scheduled_for = Column(DateTime, nullable=True)  # 计划触发时间（调度幂等）
    expected_run_at = Column(DateTime)  # 已废弃：与 scheduled_for 双写一个版本后删除
    retry_of_run_id = Column(BigInteger, nullable=True)
    attempt = Column(Integer, nullable=False, default=1, server_default="1")
    # ---- 版本 ----
    revision_id = Column(BigInteger, ForeignKey("code_revision.id", name="fk_task_instance_revision_id"), nullable=True)
    crawlo_version = Column(String(32), nullable=True)
    # ---- 参数 ----
    spider_args = Column(JSON, nullable=True)  # P3 结构化 -a（P1 不写）
    settings = Column(JSON, nullable=True)  # P3 结构化 -s（P1 不写）
    env = Column(JSON, nullable=True)  # 用户设置的任务环境变量
    legacy_args = Column(Text, nullable=True)  # 整串命令行参数（原 stats.args），P3 结构化之前原样追加到命令末尾
    timeout_seconds = Column(Integer, nullable=True)  # 生效的超时：0 = 不限；NULL = 未记录（旧数据）
    # ---- 状态 ----
    status = Column(Enum(TaskStatus), default=TaskStatus.PENDING)
    desired_state = Column(String(16), nullable=False, default="run", server_default="run")  # run|pause|stop
    desired_state_at = Column(DateTime, nullable=True)  # desired_state 最近一次变更时间（STOPPING 宽限期起点）
    paused_at = Column(DateTime, nullable=True)  # 本次进入 PAUSED 的时间（恢复后清空；RUN_PAUSE_MAX_SECONDS 起点）
    finish_reason = Column(String(64), nullable=True)  # Crawlo 关闭原因 / 平台判定原因
    failure_class = Column(String(32), nullable=True)  # no_capacity|env_error|heartbeat_lost|...（见 run_state）
    exit_code = Column(Integer, nullable=True)
    worker_node = Column(String(64))
    container_id = Column(String(64))
    process_id = Column(Integer)  # 本地进程 PID (非Docker模式)
    deploy_mode = Column(Enum(DeployMode), default=DeployMode.LOCAL)  # local / ssh / docker / agent
    # D4：Crawlo 分布式模式字段
    distribution_mode = Column(String(32), default="standalone")  # standalone / distributed（V3 P4 统一为 distributed）
    shared_redis_url = Column(String(256))  # 模式 C 共享 Redis 地址（旧字段；新代码不落明文）
    worker_count = Column(Integer, default=1)  # 分布式 worker 数（run_worker 行数）
    redis_namespace = Column(String(128))  # Crawlo Redis Key 命名空间（{project_name}:{spider}）
    # ---- V3 P4 分布式运行（计划 4.3 / 6.3） ----
    cluster_connection_id = Column(BigInteger, ForeignKey("cluster_connection.id",
                                                          name="fk_task_instance_cluster_connection_id"), nullable=True)
    project_name = Column(String(128), nullable=True)  # Crawlo PROJECT_NAME（分布式命名空间）
    resume_from_run_id = Column(BigInteger, nullable=True)  # 断点续爬来源运行（后续任务使用）
    checkpoint_dir = Column(String(512), nullable=True)  # 节点上检查点目录标识（仅记录）
    has_checkpoint = Column(Boolean, nullable=False, default=False, server_default=false())  # 终态时是否留有可续断点
    # 领取时解析出的密钥值快照（加密的 JSON 列表）：日志读取时按它打码，密钥轮换 / 删除后旧日志仍不泄露
    secret_values_enc = Column(Text, nullable=True)
    memory_limit = Column(String(16), nullable=True)  # Docker 内存限制，如 "512m" / "1g"
    cpu_limit = Column(Float, nullable=True)  # Docker CPU 配额（核数）
    workspace = Column(String(512))  # SSH模式服务器工作目录
    # ---- 时间 ----
    queued_at = Column(DateTime, nullable=True)
    claimed_at = Column(DateTime, nullable=True)  # 执行器开始处理（Agent 领取 / 推送式执行器开始准备）
    started_at = Column(DateTime)
    finished_at = Column(DateTime)
    last_heartbeat_at = Column(DateTime, nullable=True)
    duration = Column(DECIMAL(10, 2))  # 运行时长(秒)
    # ---- 统计 ----
    stats = Column(JSON)  # 全量统计（P1 起不再存放 args / env / timeout_seconds / stop_requested）
    requests = Column(Integer, nullable=True, default=0, server_default="0")
    responses = Column(Integer, nullable=True, default=0, server_default="0")
    items = Column(Integer, nullable=True, default=0, server_default="0")
    errors = Column(Integer, nullable=True, default=0, server_default="0")
    bytes = Column(BigInteger, nullable=True, default=0, server_default="0")
    log_url = Column(String(512))
    error_message = Column(Text)  # 错误信息
    # 旧统计列：保留一个版本，与 responses / items / errors 双写
    pages_crawled = Column(Integer, default=0)  # 爬取页面数
    items_scraped = Column(Integer, default=0)  # 采集条目数
    errors_count = Column(Integer, default=0)  # 错误数量
    created_at = Column(DateTime, default=cn_now)

    # Relationships
    schedule = relationship("Schedule", back_populates="task_instances")
    spider = relationship("Spider", back_populates="task_instances")
    node = relationship("Node", back_populates="task_instances")
    server = relationship("Server")
    revision = relationship("CodeRevision")
    workers = relationship("RunWorker", back_populates="run", cascade="all, delete-orphan")


# V3 计划 4.3：run 由 task_instance 演进而来。P1 只在模型层起别名，下一阶段改表名（ID 沿用）。
Run = TaskInstance


class RunWorker(Base):
    """一次运行的一个执行进程（计划 4.3）。P1 单机运行每个任务写一行，不承担调度逻辑。"""
    __tablename__ = "run_worker"
    __table_args__ = (
        UniqueConstraint("run_id", "worker_id", name="uq_run_worker_run_worker"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    run_id = Column(BigInteger, ForeignKey("task_instance.id", name="fk_run_worker_run_id", ondelete="CASCADE"),
                    nullable=False, index=True)
    server_id = Column(BigInteger, nullable=True)  # P1 写 node_id（P2 合并为 server）
    worker_id = Column(String(64), nullable=False, default="w0")
    claimed_at = Column(DateTime, nullable=True)  # 分布式：被某台服务器领取的时间（单机沿用 run.claimed_at）
    status = Column(String(16), nullable=True)
    exit_code = Column(Integer, nullable=True)
    failure_class = Column(String(32), nullable=True)
    error_message = Column(Text, nullable=True)
    last_heartbeat_at = Column(DateTime, nullable=True)
    log_path = Column(String(512), nullable=True)
    log_bytes = Column(BigInteger, nullable=True)  # Agent v1：已确认的日志字节 offset（含截断后丢弃的部分）
    # Agent v1：最近一次被 Agent 确认的指令 ID；对账时 Agent 连续未上报的次数
    command_ack = Column(String(128), nullable=True)
    missing_reports = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    run = relationship("TaskInstance", back_populates="workers")


class RunEvent(Base):
    """Agent 上报的运行事件（协议 v1 的 runs/{id}/events）：按 (run_id, attempt, worker_id, seq) 去重，同时是事件流水。"""
    __tablename__ = "run_event"
    __table_args__ = (
        UniqueConstraint("run_id", "attempt", "worker_id", "seq", name="uq_run_event_run_attempt_worker_seq"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    run_id = Column(BigInteger, ForeignKey("task_instance.id", name="fk_run_event_run_id", ondelete="CASCADE"),
                    nullable=False)
    attempt = Column(Integer, nullable=False)
    worker_id = Column(String(64), nullable=False, default="w0", server_default="w0")
    seq = Column(BigInteger, nullable=False)
    type = Column(String(32), nullable=False)
    server_id = Column(BigInteger, nullable=True)
    outcome = Column(String(16), nullable=True)  # applied | ignored | stale
    payload = Column(JSON, nullable=True)
    agent_at = Column(String(40), nullable=True)  # Agent 本机时间（原样保存，不参与判定）
    created_at = Column(DateTime, default=cn_now)


class ScheduleFire(Base):
    """调度触发记录（计划 4.3 / 5.5）。

    outcome：created / retry / skipped_overlap / skipped_misfire / skipped_retry / failed /
    paused_no_agent（V3 P5：目标没有 Agent v1，调度被自动暂停）/
    pending（占槽标记：与 next_fire_at 推进同一事务写入，创建运行后原地改为最终结果；中断时由
    schedule_engine.recover_pending_fires 补记）。
    """
    __tablename__ = "schedule_fire"
    __table_args__ = (
        Index("ix_schedule_fire_schedule_created", "schedule_id", "created_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    schedule_id = Column(BigInteger, nullable=False)
    scheduled_for = Column(DateTime, nullable=True)  # 计划触发时刻（北京时间 naive，与既有列约定一致）
    outcome = Column(String(32), nullable=False)
    attempt = Column(Integer, nullable=True)  # 第几次尝试（自动重试写入 attempt+1；run-now 为空）
    run_id = Column(BigInteger, nullable=True)
    message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=cn_now)


class EventOutbox(Base):
    """事件外发箱（计划 5.1）：每次运行状态转换写一条；由告警引擎（services/alert_engine.py，scheduler / all
    角色的周期循环）按 id 顺序消费并写 processed_at，超过 EVENT_OUTBOX_RETENTION_DAYS 的行由代码包回收周期清理。"""
    __tablename__ = "event_outbox"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    type = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=cn_now, index=True)
    processed_at = Column(DateTime, nullable=True, index=True)


class CodeRevision(Base):
    """代码版本（计划 4.2，内容不可变，V3 P3 改为按项目编号）。

    - 唯一键 (project_id, digest) 与 (project_id, seq)；spider_id 保留可空列供历史（P1 按爬虫版本），不再新写。
    - 代码包：{UPLOAD_DIR}/artifacts/<digest>.tar.gz（确定性打包，相同内容共用一个文件）。
    - spiders / check_result：静态发现的爬虫与校验结果；status：ready / failed / purged。
    """
    __tablename__ = "code_revision"
    __table_args__ = (
        UniqueConstraint("project_id", "digest", name="uq_code_revision_project_digest"),
        UniqueConstraint("project_id", "seq", name="uq_code_revision_project_seq"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    project_id = Column(BigInteger, nullable=False, index=True)
    spider_id = Column(BigInteger, nullable=True)  # 历史兼容：P1 按爬虫版本的行保留，新版本不写
    seq = Column(Integer, nullable=False)
    digest = Column(String(64), nullable=False, index=True)  # sha256（未压缩的确定性 tar 流）
    artifact_key = Column(String(255), nullable=False)  # 相对 UPLOAD_DIR：artifacts/<digest>.tar.gz
    size = Column(BigInteger, nullable=True)  # 代码包字节数（压缩后）
    source = Column(String(16), nullable=False, default="snapshot")  # migrated|snapshot|upload|git|template
    git_commit = Column(String(64), nullable=True)
    message = Column(String(512), nullable=True)
    requirements_digest = Column(String(64), nullable=True)
    python_version = Column(String(32), nullable=True)
    crawlo_version = Column(String(32), nullable=True)
    spiders = Column(JSON, nullable=True)       # 发现结果：[{name, class, module, allowed_domains}]
    check_result = Column(JSON, nullable=True)  # 校验结果（crawlo.cfg / 冲突 / 警告）
    build_log = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="ready", server_default="ready")  # ready|failed|purged
    created_by = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=cn_now)
    last_used_at = Column(DateTime, nullable=True)  # 最近一次被运行钉住（回收按此计算保留期）


class RevisionEvent(Base):
    """版本发布 / 回滚 / 同步 / 上传事件（V3 P3）"""
    __tablename__ = "revision_event"
    __table_args__ = (
        Index("ix_revision_event_project_created", "project_id", "created_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    project_id = Column(BigInteger, ForeignKey("project.id", name="fk_revision_event_project_id", ondelete="CASCADE"),
                        nullable=False)
    from_revision_id = Column(BigInteger, ForeignKey("code_revision.id", name="fk_revision_event_from_revision_id"),
                              nullable=True)
    to_revision_id = Column(BigInteger, ForeignKey("code_revision.id", name="fk_revision_event_to_revision_id"),
                            nullable=True)
    action = Column(String(16), nullable=False)  # publish | rollback | sync | upload
    actor = Column(String(128), nullable=True)
    created_at = Column(DateTime, default=cn_now)


class ProjectJob(Base):
    """项目代码后台作业（V3 P3）：sync（Git 镜像同步）/ build（发现与校验）。

    API 只写库排队（pending），由 scheduler / all 角色进程领取执行（services/job_queue.py + project_jobs.py）；
    log 为逐行追加的文本日志（不含凭据明文）。
    """
    __tablename__ = "project_job"
    __table_args__ = (
        Index("ix_project_job_project_created", "project_id", "created_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    project_id = Column(BigInteger, ForeignKey("project.id", name="fk_project_job_project_id", ondelete="CASCADE"),
                        nullable=False)
    type = Column(String(16), nullable=False)  # sync | build
    status = Column(String(16), nullable=False, default="pending", server_default="pending")  # pending|running|succeeded|failed
    params = Column(JSON, nullable=True)
    log = Column(Text, nullable=True)
    message = Column(String(512), nullable=True)
    revision_id = Column(BigInteger, ForeignKey("code_revision.id", name="fk_project_job_revision_id"),
                         nullable=True)
    created_by = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=cn_now)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


# ==================== Phase 2: 部署引擎（V3 删除，模型暂留） ====================

class DeployStatus(str, enum.Enum):
    PENDING = "pending"
    BUILDING = "building"
    DEPLOYING = "deploying"
    SUCCESS = "success"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class DeployStrategy(str, enum.Enum):
    BLUE_GREEN = "blue_green"  # 蓝绿部署
    ROLLING = "rolling"        # 滚动更新
    RECREATE = "recreate"      # 重新创建


class Deploy(Base):
    # V3 删除：部署模块（deploy.py / deploy_service.py）已删除。表与模型暂留（3.1 删除）；
    # P3 已删除 project_version 表，version_id 保留普通列（无外键）。
    __tablename__ = "deploy"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    project_id = Column(BigInteger, ForeignKey("project.id"), nullable=False)
    version_id = Column(BigInteger, nullable=False)
    strategy = Column(Enum(DeployStrategy), nullable=False, default=DeployStrategy.RECREATE)
    status = Column(Enum(DeployStatus), default=DeployStatus.PENDING)
    target_env = Column(String(32), default="production")  # production/staging
    node_id = Column(BigInteger, ForeignKey("node.id"))
    container_ids = Column(JSON)  # 存储容器 ID 列表
    error_message = Column(Text)
    deployed_by = Column(BigInteger, ForeignKey("user.id"))
    started_at = Column(DateTime)
    finished_at = Column(DateTime)
    created_at = Column(DateTime, default=cn_now)
    
    # Relationships
    project = relationship("Project")
    node = relationship("Node")
    deployer = relationship("User")


class NodeStatus(str, enum.Enum):
    ONLINE = "online"
    OFFLINE = "offline"
    DRAINING = "draining"  # 正在排空
    MAINTENANCE = "maintenance"


class ServerStatus(str, enum.Enum):
    UNKNOWN = "unknown"
    ONLINE = "online"
    OFFLINE = "offline"
    MAINTENANCE = "maintenance"


class Server(Base):
    """真实服务器（宿主机）"""

    __tablename__ = "server"
    __table_args__ = (
        UniqueConstraint("agent_id", name="uq_server_agent_id"),
        UniqueConstraint("token_prefix", name="uq_server_token_prefix"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), unique=True, nullable=False, index=True)
    host = Column(String(256), nullable=False)
    os_type = Column(String(64))
    os_version = Column(String(128))
    cpu_cores = Column(Integer, default=0)
    memory_total = Column(BigInteger, default=0)
    disk_total = Column(BigInteger, default=0)
    region = Column(String(64))
    labels = Column(JSON)
    description = Column(String(512))
    status = Column(Enum(ServerStatus), default=ServerStatus.UNKNOWN)
    last_probed_at = Column(DateTime)
    # ---- V3 P2（计划 4.4）：归属与人设状态 ----
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_server_team_id"), nullable=True, index=True)  # 空 = 全平台共享
    is_local = Column(Boolean, nullable=False, default=False, server_default=false())  # 控制面本机的 Agent
    # 人设置：active | draining | maintenance | disabled（非 active 时不再领取新任务；reaper 不写）
    admin_state = Column(String(16), nullable=False, default="active", server_default="active")
    # ---- Agent（协议 v1，docs/designs/agent-protocol-v1.md）；agent_state 由心跳 / reaper 推导 ----
    # never_enrolled | online | offline | incompatible | upgrading
    agent_state = Column(String(16), nullable=False, default="never_enrolled", server_default="never_enrolled")
    agent_id = Column(String(64), nullable=True)
    agent_version = Column(String(32), nullable=True)
    protocol_version = Column(Integer, nullable=True)
    boot_id = Column(String(64), nullable=True)
    heartbeat_seq = Column(BigInteger, nullable=True)  # 本次启动（boot_id）内已处理的最大心跳序号
    last_heartbeat_at = Column(DateTime, nullable=True)
    # ---- 令牌：明文只在签发时返回一次，库里只存 SHA-256 ----
    token_prefix = Column(String(16), nullable=True)  # cpn_<prefix>_<secret>，轮换不变
    token_hash = Column(String(64), nullable=True)
    prev_token_hash = Column(String(64), nullable=True)  # 轮换宽限期内仍有效的旧令牌
    prev_token_expires_at = Column(DateTime, nullable=True)
    enroll_token_hash = Column(String(64), nullable=True, index=True)  # 一次性注册令牌 cpe_<secret>
    enroll_expires_at = Column(DateTime, nullable=True)
    enroll_agent_id = Column(String(64), nullable=True)  # 已用该注册令牌注册的 agent_id（重复调用幂等）
    # ---- 能力与容量 ----
    capabilities = Column(JSON, nullable=True)  # os, arch, pythons, runtimes, docker_version, browsers ...
    slots_total = Column(Integer, nullable=False, default=0, server_default="0")  # 管理员设置的槽位；0 = 以 Agent 上报为准
    slots_reported = Column(Integer, nullable=True)  # Agent 上报的槽位
    resources = Column(JSON, nullable=True)  # 最新资源快照
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    # Relationships
    nodes = relationship("Node", back_populates="server")


class ServerAccess(Base):
    """服务器的 SSH 管理通道（计划 4.4）：只用于安装、升级、卸载、诊断 Agent，不执行任务。

    P2 只建表；node 表的 SSH 凭据迁移到这里由"服务器合并"任务完成。
    """
    __tablename__ = "server_access"
    __table_args__ = (
        UniqueConstraint("server_id", name="uq_server_access_server_id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    server_id = Column(BigInteger, ForeignKey("server.id", name="fk_server_access_server_id", ondelete="CASCADE"),
                       nullable=False)
    host = Column(String(256), nullable=True)  # 空 = 使用 server.host
    port = Column(Integer, nullable=False, default=22, server_default="22")
    user = Column(String(64), nullable=True)
    auth_type = Column(String(16), nullable=False, default="key", server_default="key")  # password | key
    secret_enc = Column(Text, nullable=True)  # 口令或私钥（Fernet 加密）
    host_key_fingerprint = Column(String(128), nullable=True)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)


class ServerJob(Base):
    """服务器管理通道上的后台作业（计划 6.4）：安装 / 升级 / 诊断 Agent v1。

    API 只写库排队（pending），由 scheduler / all 角色进程领取执行（services/job_queue.py +
    agent_deploy_service.py，不阻塞事件循环，修 N7）；log 为逐行追加的文本日志（不含任何令牌明文）。"""
    __tablename__ = "server_job"
    __table_args__ = (
        Index("ix_server_job_server_created", "server_id", "created_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    server_id = Column(BigInteger, ForeignKey("server.id", name="fk_server_job_server_id", ondelete="CASCADE"),
                       nullable=False)
    type = Column(String(16), nullable=False)  # install | upgrade | diagnose
    status = Column(String(16), nullable=False, default="pending", server_default="pending")  # pending|running|succeeded|failed
    params = Column(JSON, nullable=True)  # server_url、stop_legacy 等（不含令牌）
    log = Column(Text, nullable=True)
    message = Column(String(512), nullable=True)  # 结果摘要
    created_by = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=cn_now)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class Node(Base):
    __tablename__ = "node"
    
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), unique=True, nullable=False, index=True)
    host = Column(String(256), nullable=False)
    port = Column(Integer, default=2375)  # Docker API 端口 / SSH 端口
    connect_type = Column(String(16), default="docker")  # ssh / agent / docker
    ssh_host = Column(String(256))      # SSH 连接地址（与 host 解耦）
    ssh_port = Column(Integer, default=22)  # SSH 端口
    ssh_user = Column(String(64), default="root")  # SSH 用户
    ssh_pwd = Column(String(512))       # SSH 密码
    ssh_key = Column(Text)              # SSH 私钥
    docker_host = Column(String(256))  # Docker socket 路径
    status = Column(Enum(NodeStatus), default=NodeStatus.OFFLINE)
    labels = Column(JSON)  # 节点标签
    resources = Column(JSON)  # CPU、内存、磁盘信息
    os_type = Column(String(64))        # Linux / Windows / macOS
    os_version = Column(String(128))    # Ubuntu 22.04 LTS
    cpu_cores = Column(Integer, default=0)  # CPU 核数
    memory_total = Column(BigInteger, default=0)  # 总内存 (bytes)
    disk_total = Column(BigInteger, default=0)   # 总磁盘 (bytes)
    cpu_usage = Column(DECIMAL(5,2), default=0.00)    # CPU 使用率 %
    memory_usage = Column(DECIMAL(5,2), default=0.00) # 内存使用率 %
    disk_usage = Column(DECIMAL(5,2), default=0.00)   # 磁盘使用率 %
    agent_version = Column(String(32))  # Agent 版本号
    protocol_version = Column(Integer, default=0)  # Agent 协议版本号（递增整数）
    agent_status = Column(String(16), default="offline")  # agent 状态
    # 旧 Agent 令牌明文列：p5_fixes 起不再写入（迁移回填哈希后清空），3.1 删除
    agent_token = Column(String(64), nullable=True, index=True)
    # 旧 Agent 令牌的 SHA-256 hex（与 Agent v1 server.token_hash 同算法）；明文只在创建 / 轮换时返回一次
    agent_token_hash = Column(String(64), nullable=True, index=True)
    server_id = Column(BigInteger, ForeignKey("server.id"), nullable=True, index=True)
    public_ip = Column(String(64))      # 公网 IP
    private_ip = Column(String(64))     # 内网 IP
    container_count = Column(Integer, default=0)
    last_heartbeat = Column(DateTime)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)
    
    # Relationships
    server = relationship("Server", back_populates="nodes")
    containers = relationship("Container", back_populates="node")
    deploys = relationship("Deploy", back_populates="node")
    task_instances = relationship("TaskInstance", back_populates="node")


class ContainerStatus(str, enum.Enum):
    CREATED = "created"
    RUNNING = "running"
    PAUSED = "paused"
    RESTARTING = "restarting"
    EXITED = "exited"
    DEAD = "dead"


class Container(Base):
    # V3 删除：只由已删除的部署模块写入，统计与排空不再读取。P0 不加迁移，表与模型暂留，代码中已无读写；P1 随迁移一并删除（见 docs/v3-refactor-plan.md）
    __tablename__ = "container"
    
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    container_id = Column(String(128), unique=True, nullable=False, index=True)
    name = Column(String(256), nullable=False, index=True)
    node_id = Column(BigInteger, ForeignKey("node.id"), nullable=False)
    project_id = Column(BigInteger, ForeignKey("project.id"), nullable=False)
    version_id = Column(BigInteger)  # P3 删除 project_version 表后保留普通列
    image = Column(String(256), nullable=False)
    status = Column(Enum(ContainerStatus), default=ContainerStatus.CREATED)
    ports = Column(JSON)  # 端口映射
    environment = Column(JSON)  # 环境变量
    resource_limits = Column(JSON)  # 资源限制
    health_check = Column(JSON)  # 健康检查配置
    created_at = Column(DateTime, default=cn_now)
    started_at = Column(DateTime)
    stopped_at = Column(DateTime)
    
    # Relationships
    node = relationship("Node", back_populates="containers")
    project = relationship("Project")


# ==================== 告警（V3 P4 重做） ====================

class AlertRuleType(str, enum.Enum):
    """告警规则类型（V3 计划 5.6）。P4 扩展为按运行 / 调度 / 服务器对象评估。"""
    RUN_FAILED = "run_failed"
    RUN_TIMEOUT = "run_timeout"
    RUN_LOST = "run_lost"
    CONSECUTIVE_FAILURES = "consecutive_failures"
    ZERO_ITEMS = "zero_items"
    ITEMS_DROP = "items_drop"
    ERROR_RATE = "error_rate"
    DURATION_ANOMALY = "duration_anomaly"
    STALE_SPIDER = "stale_spider"
    SCHEDULE_MISSED = "schedule_missed"
    NODE_OFFLINE = "node_offline"
    QUEUE_BACKLOG = "queue_backlog"
    DEAD_LETTER = "dead_letter"
    RUNTIME_ALERT = "runtime_alert"


class AlertScopeType(str, enum.Enum):
    TEAM = "team"
    PROJECT = "project"
    SPIDER = "spider"
    SERVER_LABEL = "server_label"


class AlertSeverity(str, enum.Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AlertRule(Base):
    __tablename__ = "alert_rule"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False)
    rule_type = Column(String(32), nullable=False)
    # 归属团队：空 = 平台级规则（仅管理员可创建）
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_alert_rule_team_id"), nullable=True)
    # 作用范围（历史列，P4 兼容保留；scope_type / scope_ref 为准）
    spider_id = Column(BigInteger, ForeignKey("spider.id"), nullable=True)
    project_id = Column(BigInteger, ForeignKey("project.id"), nullable=True)
    # V3 P4 作用域：team / project / spider / server_label
    scope_type = Column(String(16), nullable=False, default="team", server_default="team")
    scope_ref = Column(JSON, nullable=True)
    # 规则参数：旧 threshold / window_minutes 兼容保留；新参数放 config JSON
    threshold = Column(Integer, default=1)
    window_minutes = Column(Integer, default=60)
    cooldown_minutes = Column(Integer, default=30)
    config = Column(JSON, nullable=True)
    severity = Column(Enum(AlertSeverity), default=AlertSeverity.WARNING)
    enabled = Column(Boolean, default=True)
    silent_until = Column(DateTime, nullable=True)
    notify_on_resolve = Column(Boolean, nullable=False, default=False, server_default=false())
    created_by = Column(BigInteger, ForeignKey("user.id"), nullable=True)
    created_at = Column(DateTime, default=cn_now)
    updated_at = Column(DateTime, default=cn_now, onupdate=cn_now)

    # Relationships
    records = relationship("AlertRecord", back_populates="rule", cascade="all, delete-orphan")
    channel_links = relationship("AlertRuleChannel", back_populates="rule", cascade="all, delete-orphan")


class AlertRuleChannel(Base):
    """规则与通知渠道的多对多绑定。"""
    __tablename__ = "alert_rule_channel"
    __table_args__ = (
        UniqueConstraint("rule_id", "channel_id", name="uq_alert_rule_channel"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    rule_id = Column(BigInteger, ForeignKey("alert_rule.id", name="fk_alert_rule_channel_rule_id", ondelete="CASCADE"),
                     nullable=False)
    channel_id = Column(BigInteger, ForeignKey("alert_channel.id", name="fk_alert_rule_channel_channel_id",
                                               ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, default=cn_now)

    rule = relationship("AlertRule", back_populates="channel_links")
    channel = relationship("AlertChannel", back_populates="rule_links")


class AlertRecord(Base):
    __tablename__ = "alert_record"
    __table_args__ = (
        Index("ix_alert_record_fingerprint_status", "fingerprint", "status"),
        Index("ix_alert_record_team_created", "team_id", "created_at"),
        Index("ix_alert_record_status", "status"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    rule_id = Column(BigInteger, ForeignKey("alert_rule.id"), nullable=False)
    event_type = Column(String(32), nullable=False)  # 对应 rule_type 值
    target_id = Column(BigInteger)  # 对象 ID：爬虫 / 服务器 / 调度等
    target_name = Column(String(128))  # 对象名称
    team_id = Column(BigInteger, nullable=True)  # 归属团队（冗余，列表按团队过滤用）
    message = Column(Text, nullable=False)
    severity = Column(Enum(AlertSeverity), default=AlertSeverity.WARNING)
    acknowledged = Column(Boolean, default=False)
    acknowledged_by = Column(BigInteger, ForeignKey("user.id"), nullable=True)
    acknowledged_at = Column(DateTime, nullable=True)
    # V3 P4：firing / resolved 状态与按"规则 + 对象"指纹去重
    status = Column(String(16), nullable=False, default="firing", server_default="firing")
    fingerprint = Column(String(128), nullable=False, default="", server_default="")
    occurrence_count = Column(Integer, nullable=False, default=1, server_default="1")
    first_seen_at = Column(DateTime, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(BigInteger, nullable=True)  # 手动解决人 user.id；自动恢复为空
    rule_snapshot = Column(JSON, nullable=True)  # 触发时的规则名 / 级别 / 阈值 / 参数
    created_at = Column(DateTime, default=cn_now)

    # Relationships
    rule = relationship("AlertRule", back_populates="records")
    outbox_items = relationship("AlertOutbox", back_populates="record", cascade="all, delete-orphan")


class AlertChannelType(str, enum.Enum):
    DINGTALK = "dingtalk"
    FEISHU = "feishu"
    WECOM = "wecom"
    EMAIL = "email"
    WEBHOOK = "webhook"


class AlertChannel(Base):
    __tablename__ = "alert_channel"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False)
    channel_type = Column(String(16), nullable=False)
    # 历史列：旧 webhook_url 数据已迁入 config（加密），保留列兼容旧数据，新代码不写
    webhook_url = Column(String(512), nullable=True)
    team_id = Column(BigInteger, ForeignKey("team.id", name="fk_alert_channel_team_id"), nullable=True)  # 空 = 平台级
    config = Column(JSON, nullable=True)  # 敏感字段用 core.crypto 加密
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=cn_now)

    rule_links = relationship("AlertRuleChannel", back_populates="channel", cascade="all, delete-orphan")


class AlertOutbox(Base):
    """外发通知发送队列（失败按指数退避重试）。"""
    __tablename__ = "alert_outbox"
    __table_args__ = (
        Index("ix_alert_outbox_status_next", "status", "next_attempt_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    record_id = Column(BigInteger, ForeignKey("alert_record.id", name="fk_alert_outbox_record_id",
                                              ondelete="CASCADE"), nullable=False)
    channel_id = Column(BigInteger, ForeignKey("alert_channel.id", name="fk_alert_outbox_channel_id",
                                               ondelete="CASCADE"), nullable=False)
    payload = Column(JSON, nullable=True)  # 发送内容快照（firing / resolved / test）
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    last_error = Column(Text, nullable=True)
    next_attempt_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=cn_now)
    sent_at = Column(DateTime, nullable=True)

    record = relationship("AlertRecord", back_populates="outbox_items")
    channel = relationship("AlertChannel")


class AlertCursor(Base):
    """周期扫描游标（如 schedule_fire 消费位置）。"""
    __tablename__ = "alert_cursor"

    name = Column(String(64), primary_key=True)
    last_id = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=True)


# ==================== 操作审计（Wave E） ====================

class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_created_at", "created_at"),
        Index("ix_audit_log_user_id_created_at", "user_id", "created_at"),
        Index("ix_audit_log_team_id_created_at", "team_id", "created_at"),
        Index("ix_audit_log_resource", "resource_type", "resource_id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    # user / api_token / system / scheduler / agent
    actor_type = Column(String(16), default="user", server_default="user")
    user_id = Column(BigInteger, nullable=True)
    username = Column(String(128))
    token_id = Column(BigInteger, nullable=True)
    team_id = Column(BigInteger, nullable=True)
    action = Column(String(64), nullable=False)          # 点分动作，如 spider.update / auth.password.change
    result = Column(String(16), default="success", server_default="success")  # success / denied / failed
    resource_type = Column(String(32))
    resource_id = Column(String(64))
    resource_name = Column(String(256))
    changes = Column(JSON)                               # {"字段": {"from": 旧值, "to": 新值}}；敏感字段记 "***"
    method = Column(String(8))
    path = Column(String(512))
    ip = Column(String(64))
    user_agent = Column(String(256))
    request_id = Column(String(64))
    detail = Column(Text)
    created_at = Column(DateTime, default=cn_now)

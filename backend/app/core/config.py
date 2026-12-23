import os
import logging
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional
from pathlib import Path

logger = logging.getLogger(__name__)


def _resolve_env_file() -> Optional[str]:
    """
    解析 .env 文件路径，按优先级：
    1. CRAWLOPILOT_ENV_FILE 环境变量显式指定
    2. 仓库根目录 .env（本地开发：backend/app/core/config.py 上溯 4 级）
    3. 当前工作目录 .env（其他部署形态）

    都找不到则返回 None：仅使用系统环境变量（如 Docker Compose 的 environment: 注入）。

    注意（优先级语义）：本地开发时 .env 通过 load_dotenv(override=True) **覆盖**
    系统环境变量（防止 shell 旧变量干扰，见底部加载逻辑）；无 .env 时（如 Docker
    容器）系统环境变量自然生效。
    """
    candidates = [
        os.environ.get("CRAWLOPILOT_ENV_FILE"),
        Path(__file__).parent.parent.parent.parent / ".env",
        Path.cwd() / ".env",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


# 公开已知、不能用作密钥的值：源码默认值与 .env.example 中的示例值
WEAK_SECRET_VALUES = frozenset({
    "your-secret-key-change-in-production",
    "change-me-jwt-secret-key",
    "change-me-credential-key",
    "change-me",
    "changeme",
    "secret",
})
SECRET_MIN_LENGTH = 32


class Settings(BaseSettings):
    # App
    APP_NAME: str = "CrawloPilot"
    APP_VERSION: str = "3.0.0rc1"
    DEBUG: bool = False
    API_PREFIX: str = "/api/v1"
    
    # Database
    DATABASE_TYPE: str = "mysql"  # mysql 或 sqlite
    SQLITE_PATH: str = "./crawlopilot.db"
    MYSQL_HOST: str = "127.0.0.1"
    MYSQL_PORT: int = 3306
    MYSQL_USER: str = "crawlopilot"
    MYSQL_PASSWORD: str = ""  # 必须在 .env 中设置（不再提供默认口令）
    MYSQL_DATABASE: str = "crawlopilot"
    
    @property
    def DATABASE_URL(self) -> str:
        if self.DATABASE_TYPE == "sqlite":
            import os
            db_path = self.SQLITE_PATH
            if not os.path.isabs(db_path):
                db_path = os.path.join(os.path.dirname(__file__), '..', '..', '..', db_path)
            return f"sqlite:///{os.path.abspath(db_path)}"
        return f"mysql+pymysql://{self.MYSQL_USER}:{self.MYSQL_PASSWORD}@{self.MYSQL_HOST}:{self.MYSQL_PORT}/{self.MYSQL_DATABASE}"
    
    # 安全密钥
    # 兼容旧配置：仅设置 SECRET_KEY 时，JWT 与凭据加密共用（回退）。
    # 生产建议显式设置 JWT_SECRET_KEY / CREDENTIAL_ENCRYPTION_KEY 实现密钥分离。
    SECRET_KEY: str = "your-secret-key-change-in-production"
    JWT_SECRET_KEY: Optional[str] = None   # 未设置时回退 SECRET_KEY
    CREDENTIAL_ENCRYPTION_KEY: Optional[str] = None  # 未设置时回退 SECRET_KEY
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours

    # V3 P4 告警引擎（app/services/alert_engine.py，scheduler / all 角色的周期循环）
    ALERT_ENGINE_INTERVAL_SECONDS: int = 10       # 告警引擎周期（消费事件 / 扫描 / 发送通知）
    ALERT_EVENT_BATCH_SIZE: int = 100             # 每轮消费 event_outbox 的最大条数
    ALERT_OUTBOX_BATCH_SIZE: int = 50             # 每轮发送 alert_outbox 的最大条数
    ALERT_OUTBOX_MAX_ATTEMPTS: int = 5            # 单条通知最大发送尝试次数
    ALERT_OUTBOX_RETRY_BASE_SECONDS: int = 30     # 失败重试退避基数（指数退避：base * 2^(attempts-1)）
    ALERT_OUTBOX_RETRY_MAX_SECONDS: int = 3600    # 退避上限

    # 数据治理：终态任务记录保留天数（0 关闭）、每个项目保留的任务镜像数（0 关闭）
    TASK_RETENTION_DAYS: int = 90
    DOCKER_IMAGE_KEEP: int = 5

    @property
    def jwt_secret(self) -> str:
        """JWT 签名密钥：优先 JWT_SECRET_KEY，回退 SECRET_KEY"""
        return self.JWT_SECRET_KEY or self.SECRET_KEY

    @property
    def credential_secret(self) -> str:
        """凭据加密密钥：优先 CREDENTIAL_ENCRYPTION_KEY，回退 SECRET_KEY"""
        return self.CREDENTIAL_ENCRYPTION_KEY or self.SECRET_KEY

    def _secret_problems(self) -> list[str]:
        """密钥配置中会阻断启动的问题（与 DEBUG 无关）"""
        problems = []
        for label, value in (("JWT 签名密钥", self.jwt_secret),
                             ("凭据加密密钥", self.credential_secret)):
            if not value or value.strip() in WEAK_SECRET_VALUES:
                problems.append(f"{label}仍为源码默认值或 .env.example 中的示例值")
            elif len(value) < SECRET_MIN_LENGTH:
                problems.append(f"{label}长度不足 {SECRET_MIN_LENGTH} 个字符")
        if self.jwt_secret and self.jwt_secret == self.credential_secret:
            problems.append("JWT 签名密钥与凭据加密密钥相同（必须分别设置不同的随机值）")
        return problems

    def validate_secrets(self) -> None:
        """启动时校验安全密钥（任何模式都执行，DEBUG=true 不再跳过）：

        1. JWT 签名密钥与凭据加密密钥都不得为源码默认值或 .env.example 里的示例值；
        2. 两者长度都不少于 32 个字符；
        3. 两者必须不同（密钥分离）。

        生成方式：openssl rand -hex 32
        """
        problems = self._secret_problems()
        if problems:
            raise RuntimeError(
                "安全密钥配置不合格：" + "；".join(problems)
                + "。请设置 JWT_SECRET_KEY 与 CREDENTIAL_ENCRYPTION_KEY（openssl rand -hex 32）。"
            )

    def secret_warnings(self) -> list[str]:
        """返回当前密钥配置的警告列表（供管理员健康详情接口展示）"""
        warnings = self._secret_problems()
        if not self.JWT_SECRET_KEY:
            warnings.append("JWT_SECRET_KEY 未设置，回退 SECRET_KEY（建议独立设置）")
        if not self.CREDENTIAL_ENCRYPTION_KEY:
            warnings.append("CREDENTIAL_ENCRYPTION_KEY 未设置，回退 SECRET_KEY（建议独立设置）")
        return warnings

    # 开放注册：False 时 /auth/register 仅 admin 可用（内部平台建议关闭）；
    # 打开时自助注册的账号为"待审批"（status=pending），不属于任何团队，由管理员审批后才能登录
    ALLOW_OPEN_REGISTER: bool = False

    # 登录失败锁定：连续失败 LOGIN_MAX_FAILURES 次锁定 LOGIN_LOCK_MINUTES 分钟
    LOGIN_MAX_FAILURES: int = 5
    LOGIN_LOCK_MINUTES: int = 15

    # 可信反向代理（逗号分隔的 IP 或 CIDR，如 "127.0.0.1,10.0.0.0/8"）。
    # 只有请求的直接来源在名单内时才读取 X-Forwarded-For，否则一律用 TCP 对端地址（防伪造来源 IP）。
    TRUSTED_PROXIES: str = ""

    # Redis（Wave D：分布式模式基础设施；TaskStateStore 心跳、Crawlo 分布式队列）
    REDIS_URL: Optional[str] = None  # e.g. redis://127.0.0.1:6379/0
    REDIS_ENABLED: bool = False  # 由启动时根据 REDIS_URL 自动判断
    
    # Docker
    DOCKER_HOST: str = "unix:///var/run/docker.sock"

    # 上传/代码/日志根目录
    # 默认相对路径 "uploads"（本地开发 = backend/uploads，Docker = /app/uploads 挂载卷）
    # 生产环境务必配置绝对路径，如 /data/crawlopilot/uploads
    UPLOAD_DIR: str = "uploads"

    # 后台任务总开关：False 时 lifespan 不做任务对账，不启动调度引擎、reaper、代码包 / 日志回收、
    # 数据治理、Redis、告警引擎、后台作业循环。仅供进程内测试使用。
    BACKGROUND_TASKS_ENABLED: bool = True

    # V3 P2 进程角色（app/worker.py）：
    #   all（默认）  ：单进程部署，HTTP API + 调度引擎 + 周期任务（reaper、代码包 / 日志回收、告警引擎、
    #                  项目 / 服务器后台作业执行等）
    #   api          ：只提供 HTTP API；调度修改只写库（next_fire_at），后台作业只写库排队（pending），
    #                  均由 scheduler 进程执行
    #   scheduler    ：不提供 HTTP（python -m app.worker / scripts/run_scheduler.py），运行调度引擎、周期任务与
    #                  后台作业；触发 / 事件消费 / 作业领取都靠条件 UPDATE 防重，建议单副本
    PROCESS_ROLE: str = "all"
    # 仅用于调度心跳文件 / 就绪检查的宽限计算（旧版定义增量同步与选主锁已移除）
    SCHEDULER_SYNC_INTERVAL_SECONDS: int = 15
    # V3 P4 调度引擎周期（app/worker.py 周期任务调用 schedule_engine.tick / retry_tick）
    SCHEDULER_TICK_INTERVAL_SECONDS: int = 5
    # 调度进程心跳文件（compose 健康检查 `python -m app.worker --healthcheck` 读取）；空 = 系统临时目录下的默认文件
    SCHEDULER_HEARTBEAT_FILE: str = ""
    # 调度触发占槽标记（schedule_fire.outcome=pending）超过该秒数仍未完成 → 视为触发进程中断，补记 created / failed
    SCHEDULE_FIRE_PENDING_STALE_SECONDS: int = 900

    # 后台作业（project_job：Git 同步 / 构建；server_job：Agent 安装 / 升级 / 诊断，services/job_queue.py）
    # API 只写库排队（pending），scheduler / all 角色的作业循环用条件 UPDATE 领取并在线程中执行
    JOB_POLL_INTERVAL_SECONDS: int = 2             # 作业循环领取周期
    JOB_MAX_CONCURRENT: int = 4                    # 每个进程同时执行的作业数上限（项目 / 服务器作业各自计数）
    # running 超过该秒数（按 started_at）或 pending 超过该秒数未被领取 → 置为 failed（"执行进程中断"），
    # 进程启动时与每轮循环都检查；服务器作业因此不会因残留的 running 永久卡死
    JOB_STALE_SECONDS: int = 1800
    # 按作业类型覆盖，如 "sync=3600,install=2400"（类型：sync / build / install / upgrade / diagnose）
    JOB_STALE_SECONDS_BY_TYPE: str = ""

    # V3 P2 本机执行（"本地"目标 = 不选服务器 / 节点；仍需 LOCAL_EXECUTOR_ENABLED=true 且仅管理员）：
    #   agent（默认）：有在线的本机服务器（server.is_local）时创建该服务器的 Agent v1 运行；没有时回退旧本地执行器
    #   legacy       ：强制使用旧本地执行器（services/local_executor.py）
    LOCAL_EXECUTION_MODE: str = "agent"
    # scripts/setup_local_agent.py 创建的本机服务器名称
    LOCAL_AGENT_SERVER_NAME: str = "local"

    @property
    def scheduler_heartbeat_path(self) -> str:
        if self.SCHEDULER_HEARTBEAT_FILE:
            return self.SCHEDULER_HEARTBEAT_FILE
        import tempfile
        return os.path.join(tempfile.gettempdir(), "crawlopilot-scheduler.heartbeat")

    # V3 P1 运行回收（reaper，app/services/run_reaper.py）
    RUN_REAPER_INTERVAL_SECONDS: int = 30      # reaper 周期
    RUN_HEARTBEAT_INTERVAL_SECONDS: int = 15   # 执行器写心跳的间隔
    RUN_HEARTBEAT_TIMEOUT_SECONDS: int = 120   # RUNNING / PAUSED 心跳超过该时长判 LOST；并发守卫也不再计入
    RUN_QUEUE_TIMEOUT_SECONDS: int = 600       # 排队（未领取）超过该时长判 FAILED(no_capacity)；0 关闭
    RUN_PREPARE_TIMEOUT_SECONDS: int = 900     # 准备阶段（已领取未启动）超过该时长判 FAILED(prepare_timeout)；0 关闭
    RUN_STOP_GRACE_SECONDS: int = 60           # STOPPING 宽限期：之后有心跳判 CANCELLED，无心跳判 LOST
    # 单机 / 分布式暂停（PAUSED）的上限：超过后由控制面下发 stop（reaper，仅 Agent v1 运行）。0 = 不限。
    # 暂停期间本地运行超时冻结、Agent 心跳照常上报 paused，见 docs/designs/agent-protocol-v1.md「暂停语义」
    RUN_PAUSE_MAX_SECONDS: int = 86400

    # V3 P1 代码版本与工作目录（app/services/code_revision.py）
    CODE_REVISION_RETENTION_DAYS: int = 30     # 非最新、无活跃运行引用的版本超过该天数未使用则回收代码包；0 关闭
    RUN_WORKDIR_RETENTION_HOURS: int = 24      # 终态任务的本机工作目录（代码包解出的副本）保留时长
    EVENT_OUTBOX_RETENTION_DAYS: int = 7       # event_outbox 保留天数（告警引擎消费；超期行不论是否已处理都删除）
    ARTIFACT_GC_INTERVAL_SECONDS: int = 3600   # 代码包 / 工作目录 / outbox 回收周期

    # V3 P3 项目 Git 自动同步周期（app/worker.py 周期任务；只检查 auto_sync 项目）
    PROJECT_SYNC_INTERVAL_SECONDS: int = 600

    # V3 P2 Agent 协议 v1（docs/designs/agent-protocol-v1.md，app/api/agent_v1）
    AGENT_MIN_VERSION: str = "1.0.0"              # 低于该版本的 Agent：hello / heartbeat / claim / enroll 返回 426
    AGENT_HEARTBEAT_INTERVAL_SECONDS: int = 15     # 下发给 Agent 的心跳间隔
    AGENT_OFFLINE_AFTER_SECONDS: int = 60          # 服务器心跳超过该时长 → agent_state=offline（写 server.offline 事件）
    AGENT_LOST_GRACE_SECONDS: int = 1800           # 服务器心跳超过该时长 → 其上运行中的任务判 LOST（server_lost）
    AGENT_MISSING_REPORTS_TO_LOST: int = 2         # 对账：Agent 连续 N 次心跳没有列出某个运行中的任务 → LOST
    AGENT_CLAIM_MAX_WAIT_SECONDS: int = 25         # runs/claim 长轮询上限
    AGENT_CLAIM_POLL_INTERVAL_SECONDS: float = 2.0  # 长轮询期间重查数据库的间隔（每次查询单独开关会话）
    AGENT_ENROLL_TOKEN_TTL_SECONDS: int = 3600     # 注册令牌有效期
    AGENT_TOKEN_ROTATE_GRACE_SECONDS: int = 600    # 令牌轮换后旧令牌的宽限期（新令牌首次使用后立即失效）
    AGENT_RUN_LOG_MAX_BYTES: int = 200 * 1024 * 1024  # 单任务日志上限，超出部分丢弃并标记截断
    AGENT_LOG_CHUNK_MAX_BYTES: int = 1024 * 1024   # 单次日志上传的最大字节数（超出 413）
    # 成功判定：exit_code==0 且结束原因属于该集合（逗号分隔，支持末尾 * 前缀匹配）
    AGENT_SUCCESS_REASONS: str = "finished,closespider_*"
    # V3 P4 分布式运行：队列序列化兼容开关（空 = 不传 -s QUEUE_SERIALIZATION_COMPAT；如设为 v1 则所有分布式运行附带）
    DISTRIBUTED_SERIALIZATION_COMPAT: str = ""
    # 3.0.x 分布式 worker 打散：已持有该运行某个 worker 的服务器，要等该运行连续这么多秒没有任何服务器领取
    # worker 之后才允许再领（优先分给其他服务器；只有一台服务器时等待后也能领完）。0 = 不打散（先到先得）
    DISTRIBUTED_SPREAD_WAIT_SECONDS: int = 30

    # V3 P2 运行日志与实时推送（app/services/log_store.py、GET /runs/{id}/logs、/runs/{id}/events）
    # 运行日志根目录：logs/{yyyymm}/run_{id}/{worker}.log。空 = {UPLOAD_DIR}/logs
    RUN_LOG_DIR: str = ""
    # 终态后压缩为 .log.gz（读取透明解压）；由代码包回收周期任务（run_reaper.gc_tick）执行
    RUN_LOG_GZIP: bool = False
    RUN_LOG_GZIP_DELAY_SECONDS: int = 600          # 运行结束超过该时长才压缩（留给 Agent 补传尾部日志）
    # 运行日志保留天数（新路径按月目录 + 旧 {UPLOAD_DIR}/_task_logs/task_*.log 按修改时间），0 关闭；
    # 由代码包回收周期任务（run_reaper.gc_tick → log_store.maintain）统一清理
    RUN_LOG_RETENTION_DAYS: int = 30
    # 已弃用的旧变量名：只设置了它（未设置 RUN_LOG_RETENTION_DAYS）时作为别名生效并告警，3.1 移除
    TASK_LOG_RETENTION_DAYS: Optional[int] = None
    RUN_EVENTS_POLL_SECONDS: float = 1.0           # SSE 跟读日志 / 轮询运行状态的间隔
    RUN_EVENTS_HEARTBEAT_SECONDS: float = 15.0     # SSE 心跳注释行间隔
    RUN_EVENTS_MAX_SECONDS: int = 6 * 3600         # 单条 SSE 连接最长时长（之后客户端带游标重连）

    # V3 P2 服务器合并（docs/v3-refactor-plan.md 4.4、第 8 节"旧执行器"）
    # 旧执行器（SSH / Docker / 旧 Agent 节点）：3.0 起默认关闭（P5），3.1 删除。关闭时：
    # - 创建运行（POST /runs、/spiders/{id}/run、/execution/tasks、重试、调度触发）拒绝 node 目标（400）；
    # - 新建旧节点 / 旧执行通道、调度改用 node 目标都拒绝；
    # - 调度进程定期把仍指向旧节点 / 没有 Agent v1 的服务器的启用调度自动暂停（paused_reason），
    #   列入 GET /api/v1/governance/todos。
    # 本地执行（不选目标，LOCAL_EXECUTOR_ENABLED）不受本开关影响。
    LEGACY_EXECUTORS: bool = False
    # 调度自动暂停检查周期（秒；调度进程启动时先检查一次）。0 = 只在启动时检查
    SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS: int = 600
    # Agent v1 安装时写入 Agent 配置的控制面地址（如 https://pilot.example.com）。
    # 空 = 用安装请求里的 server_url，再退回请求的 base_url
    AGENT_PUBLIC_URL: str = ""
    # 安装 / 升级作业启动 Agent 后等待其 hello 的时长（秒）
    AGENT_INSTALL_HELLO_WAIT_SECONDS: int = 90

    # V3 P4 运行环境（计划 5.4 / 5.7）
    # crawlo 版本：平台默认钉住；项目 / 爬虫可在 CRAWLO_ALLOWED_VERSIONS 允许列表内覆盖
    CRAWLO_DEFAULT_VERSION: str = ""               # 空 = 未钉住（由 Agent 用代码包 constraints / 默认版本）
    CRAWLO_ALLOWED_VERSIONS: str = ""              # 逗号分隔；空 = 不允许项目级覆盖
    CRAWLO_DEFAULT_PYTHON: str = "3.12"            # Docker 运行时未指定 Python 小版本时的默认值
    DOCKER_RUNNER_IMAGE_PREFIX: str = "crawlopilot/runner"  # 官方 runner 镜像前缀
    DOCKER_ENV_IMAGE_PREFIX: str = "crawlopilot/env"        # 依赖层镜像前缀
    DOCKER_PIDS_LIMIT: int = 512                   # 容器 --pids-limit
    DOCKER_SHM_SIZE: str = "1g"                    # 浏览器变体 --shm-size

    @model_validator(mode="after")
    def _apply_deprecated_aliases(self):
        if self.TASK_LOG_RETENTION_DAYS is not None and "RUN_LOG_RETENTION_DAYS" not in self.model_fields_set:
            logger.warning("TASK_LOG_RETENTION_DAYS 已弃用，请改用 RUN_LOG_RETENTION_DAYS（本次按别名生效）")
            self.RUN_LOG_RETENTION_DAYS = int(self.TASK_LOG_RETENTION_DAYS)
        elif self.TASK_LOG_RETENTION_DAYS is not None:
            logger.warning("TASK_LOG_RETENTION_DAYS 已弃用且被忽略（已设置 RUN_LOG_RETENTION_DAYS）")
        return self

    def job_stale_seconds(self, job_type: Optional[str] = None) -> int:
        """某类后台作业的陈旧阈值（秒）：JOB_STALE_SECONDS_BY_TYPE 覆盖 → JOB_STALE_SECONDS（下限 60）"""
        if job_type:
            for part in (self.JOB_STALE_SECONDS_BY_TYPE or "").split(","):
                key, _, val = part.partition("=")
                if key.strip() == job_type:
                    try:
                        return max(60, int(val.strip()))
                    except ValueError:
                        break
        return max(60, int(self.JOB_STALE_SECONDS or 1800))

    # CORS
    CORS_ORIGINS: list = ["http://localhost:3000", "http://localhost:8080"]
    
    model_config = SettingsConfigDict(
        env_file=_resolve_env_file(),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore"
    )


# .env 优先于系统环境变量（override=True）：本地开发防止 shell 旧变量干扰；
# Docker 容器内无 .env 文件时此逻辑天然跳过，由 compose environment: 注入生效
_ENV_FILE = _resolve_env_file()
if _ENV_FILE:
    from dotenv import load_dotenv
    load_dotenv(_ENV_FILE, override=True)

settings = Settings()

# 安全密钥校验（任何模式都执行；DEBUG 只影响日志级别等，不再放宽密钥要求）
settings.validate_secrets()

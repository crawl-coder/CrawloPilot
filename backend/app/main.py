from contextlib import asynccontextmanager
import logging
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import make_asgi_app

from app.core.config import settings

# 应用日志基础配置（uvicorn 默认不配置 root logger，业务模块的 INFO 日志会丢失）
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# SQLAlchemy echo 很吵，业务日志需要可读性
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


def _warn_if_schema_outdated():
    """库的 alembic_version 不是当前代码的 head 时告警（未运行 scripts/migrate.py）。"""
    from app.core.health import warn_if_schema_outdated
    warn_if_schema_outdated()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动和关闭时的生命周期管理"""
    # V3 P1：启动时不再 create_all（它会掩盖模型与迁移之间的漂移）。
    # 建表与升级只由 scripts/migrate.py（compose 的 migrate 服务 / start-dev.sh）负责；
    # 这里只检查库是否已迁移到当前代码的 head，没有就告警（不阻断启动；/readyz 会返回 503）。
    _warn_if_schema_outdated()

    # 密钥配置体检（A4）：开发模式 WARNING，生产模式硬拒绝
    try:
        settings.validate_secrets()
    except RuntimeError as e:
        logger.error(f"安全密钥校验失败: {e}")
        raise SystemExit(1)

    from app.worker import init_process_services, process_role, runs_background_tasks, start_background_tasks
    try:
        role = process_role()
    except RuntimeError as e:
        logger.error(str(e))
        raise SystemExit(1)

    # 测试开关：BACKGROUND_TASKS_ENABLED=false 时不做任务对账、不起任何后台循环、
    # 不启动调度器 / Redis / 告警引擎，只保留密钥校验。
    # 供进程内测试（backend/tests）使用，生产不要关闭。
    if not settings.BACKGROUND_TASKS_ENABLED:
        logger.warning("BACKGROUND_TASKS_ENABLED=false：后台任务全部关闭（仅用于测试）")
        yield
        return

    # 所有角色：告警引擎（进程内事件订阅）+ Redis
    init_process_services()

    # V3 P2：PROCESS_ROLE=api 时调度器与周期任务由独立的 scheduler 进程运行（app/worker.py）
    background = None
    if runs_background_tasks(role):
        background = start_background_tasks()
    else:
        logger.info("PROCESS_ROLE=api：本进程不运行调度器与周期任务（由 scheduler 进程负责）")

    yield

    if background is not None:
        try:
            await background.stop()
        except Exception as e:
            logger.warning(f"cleanup was interrupted: {e}")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="""
## CrawloPilot API

Crawlo 爬虫框架管理平台，提供爬虫项目全生命周期管理能力。

### 功能模块 (v1)
- **用户认证**: 用户登录、注册、Token管理
- **项目管理**: 项目CRUD、版本管理、代码上传
- **爬虫管理**: 爬虫CRUD、代码文件管理、运行/停止
- **部署执行**: 本地进程 / SSH 远程节点 / Docker
- **任务管理**: 运行（run）、状态、日志（LogStore）、SSE 实时事件流

### 认证方式
使用 JWT Bearer Token 认证，在请求头中添加:
```
Authorization: Bearer <your_token>
```

### 错误码说明
| 错误码 | 说明 |
|--------|------|
| 400 | 请求参数错误 |
| 401 | 未认证或Token失效 |
| 403 | 无权限访问 |
| 404 | 资源不存在 |
| 422 | 参数验证失败 |
| 429 | 请求频率超限 |
| 500 | 服务器内部错误 |
""",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
    contact={
        "name": "CrawloPilot Team",
        "email": "support@crawlopilot.com",
    },
    license_info={
        "name": "MIT License",
        "url": "https://opensource.org/licenses/MIT",
    },
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 请求指标中间件
from app.middleware.metrics import MetricsMiddleware
app.add_middleware(MetricsMiddleware)

# 审计中间件（V3 P1）：分配 request_id；写接口成功但未显式记审计时兜底补记；鉴权拒绝记 denied
from app.core.audit import AuditMiddleware
app.add_middleware(AuditMiddleware)


# 带错误码的异常：{"detail": 说明, "code": 错误码}（如 password_change_required、account_locked）
from fastapi import Request as _Request
from fastapi.responses import JSONResponse as _JSONResponse
from app.core.dependencies import ApiError


@app.exception_handler(ApiError)
async def _api_error_handler(request: _Request, exc: ApiError):
    return _JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": exc.code},
        headers=exc.headers,
    )

from app.services.agent_v1 import AgentError as _AgentError


@app.exception_handler(_AgentError)
async def _agent_error_handler(request: _Request, exc: _AgentError):
    """Agent 协议 v1 的错误：{"code", "detail", ...extra}（docs/designs/agent-protocol-v1.md 3.4 节）"""
    return _JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "detail": exc.detail, **exc.extra},
        headers=exc.headers,
    )

# ====== 路由注册 ======

# 认证与用户/团队管理
from app.api.v1 import auth, users, teams, tokens
app.include_router(auth.router, prefix=settings.API_PREFIX)
app.include_router(users.router, prefix=settings.API_PREFIX)
app.include_router(teams.router, prefix=settings.API_PREFIX)
app.include_router(tokens.router, prefix=settings.API_PREFIX)

# 项目管理（V3 P3：项目代码版本 / Git 同步 / 发布回滚 / 发现）
from app.api.v1 import projects, project_revisions
app.include_router(projects.router, prefix=settings.API_PREFIX)
app.include_router(project_revisions.router, prefix=settings.API_PREFIX)

# 爬虫管理
from app.api.v1 import spiders, git_credentials, secrets
app.include_router(spiders.router, prefix=settings.API_PREFIX)
app.include_router(git_credentials.router, prefix=settings.API_PREFIX)
app.include_router(secrets.router, prefix=settings.API_PREFIX)

# 集群连接（V3 P4：分布式运行使用的 Redis 连接，加密存储、脱敏返回）
from app.api.v1 import cluster_connections
app.include_router(cluster_connections.router, prefix=settings.API_PREFIX)

# 死信管理（V3 P4：按集群连接读写 Crawlo Redis Stream 死信流）
from app.api.v1 import dead_letter
app.include_router(dead_letter.router, prefix=settings.API_PREFIX)

# 部署与节点
from app.api.v1 import nodes, agent, servers
app.include_router(nodes.router, prefix=settings.API_PREFIX)
app.include_router(agent.router, prefix=settings.API_PREFIX)
app.include_router(servers.router, prefix=settings.API_PREFIX)

# Agent 协议 v1（/api/agent/v1，节点令牌鉴权；docs/designs/agent-protocol-v1.md）
from app.api import agent_v1
app.include_router(agent_v1.router)

# 任务（统一入口 /execution/tasks；旧 /task-instances 路由已收敛移除）
from app.api.v1 import execution
app.include_router(execution.router, prefix=settings.API_PREFIX)

# 运行统一入口（V3 P2：POST/GET /runs，计划 6.3）与 Agent v1 一行安装脚本
from app.api.v1 import runs, agent_install
app.include_router(runs.router, prefix=settings.API_PREFIX)
app.include_router(agent_install.router, prefix=settings.API_PREFIX)

# 定时任务
from app.api.v1 import schedules
app.include_router(schedules.router, prefix=settings.API_PREFIX)

# 告警（Wave C）
from app.api.v1 import alerts
app.include_router(alerts.router, prefix=settings.API_PREFIX)

# 操作审计（Wave E）
from app.api.v1 import audit
app.include_router(audit.router, prefix=settings.API_PREFIX)

# 升级待办（V3 P5：因无 Agent 暂停的调度、未装 Agent v1 的服务器等）
from app.api.v1 import governance
app.include_router(governance.router, prefix=settings.API_PREFIX)

# 监控（仪表盘与健康检查）
from app.api.v1 import monitoring
app.include_router(monitoring.router, prefix=settings.API_PREFIX)

# V3 P2：运行日志接口、SSE 事件流（取代 WebSocket /ws/tasks/{id}）与爬虫运行趋势
from app.api.v1 import run_logs
app.include_router(run_logs.router, prefix=settings.API_PREFIX)
app.include_router(run_logs.spider_router, prefix=settings.API_PREFIX)

# Prometheus metrics endpoint
metrics_app = make_asgi_app()


from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import PlainTextResponse


def _metrics_auth_status(authorization: str, ip: str) -> int:
    """/metrics 鉴权：与 REST 同一个 authenticate_token（JWT 或 API Token），需要 metrics:read。
    返回 HTTP 状态码（200 表示放行）。在线程里执行（同步数据库访问）。"""
    from app.core.auth import AuthError, authenticate_token
    from app.core.database import SessionLocal
    from app.core.permissions import Perm

    token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    db = SessionLocal()
    try:
        try:
            principal = authenticate_token(db, token, ip=ip)
        except AuthError:
            return 401
        if principal.user.must_change_password:
            return 403
        return 200 if principal.has(Perm.METRICS_READ) else 403
    finally:
        db.close()


class MetricsAuthMiddleware(BaseHTTPMiddleware):
    """/metrics 鉴权：Authorization: Bearer <JWT 或 cpt_ API Token>，需要 metrics:read"""

    async def dispatch(self, request, call_next):
        path = request.url.path
        if path == "/metrics" or path.startswith("/metrics/"):
            from app.core.auth import client_ip
            code = await asyncio.to_thread(
                _metrics_auth_status, request.headers.get("Authorization", ""), client_ip(request))
            if code == 401:
                return PlainTextResponse("Unauthorized", status_code=401)
            if code != 200:
                return PlainTextResponse("Forbidden: metrics:read required", status_code=403)
        return await call_next(request)


app.add_middleware(MetricsAuthMiddleware)
app.mount("/metrics", metrics_app)


@app.get("/livez")
async def livez():
    """存活检查：进程能响应即可（不访问数据库等依赖）"""
    return {"status": "alive"}


@app.get("/readyz")
async def readyz():
    """就绪检查：数据库可用、迁移版本等于代码期望的 head；本进程运行调度器时另检查选主循环。

    不就绪返回 503（compose / 负载均衡据此摘流量）。不返回异常文本。"""
    from app.core.health import readiness
    result = await asyncio.to_thread(readiness)
    return _JSONResponse(status_code=200 if result["ready"] else 503,
                         content={"status": "ready" if result["ready"] else "not_ready", **result})


@app.get("/health")
async def health_check():
    """公开的健康检查（供负载均衡 / compose 探活）。

    不返回密钥配置告警与数据库异常文本（会泄露部署细节）；
    详细信息见需要管理员的 GET {API_PREFIX}/monitoring/health/detail。"""
    from sqlalchemy import text

    health_info = {
        "status": "healthy",
        "version": settings.APP_VERSION,
        "services": {}
    }

    # 检查数据库
    from app.core.database import SessionLocal
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
        health_info["services"]["database"] = "connected"
    except Exception:
        logger.warning("健康检查：数据库连接失败", exc_info=True)
        health_info["services"]["database"] = "error"
        health_info["status"] = "degraded"

    # 检查 Redis（Wave D）
    from app.core.redis import redis_health
    redis_state = redis_health()
    health_info["services"]["redis"] = redis_state.get("status") if isinstance(redis_state, dict) else redis_state

    return health_info


@app.get("/")
async def root():
    return {
        "name": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "docs": "/docs",
        "health": "/health",
        "livez": "/livez",
        "readyz": "/readyz",
    }

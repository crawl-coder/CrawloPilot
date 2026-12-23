"""
Agent 协议 v1 路由（前缀 /api/agent/v1，独立于用户 JWT：节点令牌鉴权）

协议定稿见 docs/designs/agent-protocol-v1.md；业务逻辑在 app/services/agent_v1.py。
旧 Agent 接口（/api/v1/nodes/agent/*，app/api/v1/agent.py）保持不变，两套并存到旧 Agent 全部升级。
"""
import asyncio
import time
from types import SimpleNamespace
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.audit import AuditContext, audit_action, get_audit, no_audit
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.models import Server
from app.services import agent_v1 as svc
from app.services import agent_wake
from app.services.agent_v1 import AgentError, AgentPrincipal
from app.core.permissions import requires, AGENT_TOKEN

PREFIX = "/api/agent/v1"
router = APIRouter(prefix=PREFIX, tags=["Agent 协议 v1"])

_sleep = asyncio.sleep  # 长轮询的等待（测试替换它来断言等待期间不占数据库连接）
_NO_AUDIT = "Agent 协议 v1 内部通信（节点令牌，高频；状态变化记在运行记录与 event_outbox 里）"


# ==================== 请求体 ====================

class RunReport(BaseModel):
    run_id: int
    attempt: int = Field(ge=1)
    worker_id: Optional[str] = Field(default=None, max_length=64)
    state: Literal["preparing", "running", "paused", "stopping", "exited"]
    pid: Optional[int] = None
    log_offset: Optional[int] = Field(default=None, ge=0)


class RunRef(BaseModel):
    run_id: int
    attempt: int = Field(ge=1)
    worker_id: Optional[str] = Field(default=None, max_length=64)


class EnrollIn(BaseModel):
    agent_id: str = Field(min_length=8, max_length=64)
    agent_version: str = Field(min_length=1, max_length=32)
    hostname: Optional[str] = Field(default=None, max_length=128)


class HelloIn(BaseModel):
    agent_id: str = Field(min_length=8, max_length=64)
    boot_id: str = Field(min_length=8, max_length=64)
    agent_version: str = Field(min_length=1, max_length=32)
    protocol_version: int = 1
    hostname: Optional[str] = Field(default=None, max_length=128)
    os: Optional[str] = Field(default=None, max_length=64)
    os_version: Optional[str] = Field(default=None, max_length=128)
    arch: Optional[str] = Field(default=None, max_length=32)
    capabilities: Dict = Field(default_factory=dict)
    slots_total: Optional[int] = Field(default=None, ge=0, le=1024)
    resources: Optional[Dict] = None
    runs: List[RunReport] = Field(default_factory=list)


class SlotsIn(BaseModel):
    total: Optional[int] = Field(default=None, ge=0, le=1024)
    used: Optional[int] = Field(default=None, ge=0)


class HeartbeatIn(BaseModel):
    boot_id: str = Field(min_length=8, max_length=64)
    seq: int = Field(ge=0)
    resources: Optional[Dict] = None
    slots: Optional[SlotsIn] = None
    runs: List[RunReport] = Field(default_factory=list)
    acks: List[str] = Field(default_factory=list, max_length=1000)


class ClaimIn(BaseModel):
    slots_free: Optional[int] = Field(default=None, ge=0)
    holding: List[RunRef] = Field(default_factory=list)
    wait_s: int = Field(default=25, ge=0, le=60)
    # 3.0.x（可选，旧 Agent 不带）：响应带 commands；seen_commands = Agent 最近已收到的指令 id（不因它们提前返回）
    want_commands: bool = False
    seen_commands: List[str] = Field(default_factory=list, max_length=500)


class EventIn(BaseModel):
    seq: int = Field(ge=1)
    type: Literal["accepted", "preparing", "started", "paused", "resumed", "finished"]
    at: Optional[str] = None
    data: Dict = Field(default_factory=dict)


class EventsIn(BaseModel):
    attempt: int = Field(ge=1)
    worker_id: Optional[str] = Field(default=None, max_length=64)
    events: List[EventIn] = Field(min_length=1, max_length=100)


# ==================== 鉴权依赖 ====================

def _bearer(request: Request) -> Optional[str]:
    auth = request.headers.get("Authorization", "")
    return auth[7:].strip() if auth.startswith("Bearer ") else None


def agent_principal(request: Request) -> AgentPrincipal:
    """节点令牌鉴权：自己开关会话，返回后不持有连接（runs/claim 长轮询依赖这一点）"""
    db = SessionLocal()
    try:
        server, via_prev = svc.authenticate(db, _bearer(request))
        principal = AgentPrincipal(server_id=server.id, server_name=server.name, team_id=server.team_id,
                                   agent_id=server.agent_id, via_prev_token=via_prev)
    finally:
        db.close()
    request.state.agent = principal
    return principal


def _agent_actor(agent_id: Optional[str]):
    """审计用的身份（actor_type=agent）"""
    return SimpleNamespace(actor_type="agent", token_id=None,
                           user=SimpleNamespace(id=None, username=f"agent:{agent_id or '-'}"))


def _header_version(request: Request) -> Optional[str]:
    return request.headers.get("X-Agent-Version")


def _check_protocol_header(request: Request) -> None:
    proto = request.headers.get("X-Agent-Protocol")
    if proto is not None:
        try:
            value = int(proto)
        except ValueError:
            value = -1
        # 只校验协议版本；Agent 版本门槛由各端点自行决定（心跳不拒绝，见 svc.heartbeat）
        svc.check_version(settings.AGENT_MIN_VERSION, value)


def _server(db: Session, principal: AgentPrincipal) -> Server:
    server = db.get(Server, principal.server_id)
    if server is None:
        raise AgentError(401, "token_invalid", "服务器已删除")
    return server


# ==================== 注册与令牌 ====================

@router.post("/enroll")
@audit_action("server.agent.enroll", "server")
@requires(AGENT_TOKEN)
def enroll(data: EnrollIn, request: Request, db: Session = Depends(get_db),
           audit: AuditContext = Depends(get_audit)):
    """注册令牌（Authorization: Bearer cpe_...）换节点令牌"""
    _check_protocol_header(request)
    server, token = svc.enroll(db, _bearer(request), data.agent_id, data.agent_version, data.hostname)
    audit.log(resource=server, actor=_agent_actor(data.agent_id), detail=f"agent_id={data.agent_id}")
    db.commit()
    return {
        "server_id": server.id,
        "server_name": server.name,
        "token": token,
        "token_prefix": server.token_prefix,
        "heartbeat_interval_s": settings.AGENT_HEARTBEAT_INTERVAL_SECONDS,
        **svc.version_info(),
    }


@router.post("/token/rotate")
@audit_action("server.agent.token_rotate", "server")
@requires(AGENT_TOKEN)
def rotate_token(request: Request, principal: AgentPrincipal = Depends(agent_principal),
                 db: Session = Depends(get_db), audit: AuditContext = Depends(get_audit)):
    server = _server(db, principal)
    token, prev_expires = svc.rotate_token(db, server, principal.via_prev_token)
    audit.log(resource=server, actor=_agent_actor(principal.agent_id),
              detail="via_prev_token" if principal.via_prev_token else None)
    db.commit()
    return {
        "token": token,
        "token_prefix": server.token_prefix,
        "prev_token_expires_at": prev_expires.isoformat() if prev_expires else None,
    }


# ==================== hello / heartbeat ====================

@router.post("/hello")
@no_audit(_NO_AUDIT)
@requires(AGENT_TOKEN)
def hello(data: HelloIn, request: Request, principal: AgentPrincipal = Depends(agent_principal),
          db: Session = Depends(get_db)):
    server = _server(db, principal)
    return svc.hello(db, server, data.model_dump())


@router.post("/heartbeat")
@no_audit(_NO_AUDIT)
@requires(AGENT_TOKEN)
def heartbeat(data: HeartbeatIn, request: Request, principal: AgentPrincipal = Depends(agent_principal),
              db: Session = Depends(get_db)):
    _check_protocol_header(request)
    server = _server(db, principal)
    return svc.heartbeat(db, server, data.model_dump(), _header_version(request))


# ==================== 领取（长轮询） ====================

@router.post("/runs/claim")
@no_audit(_NO_AUDIT)
@requires(AGENT_TOKEN)
async def claim(data: ClaimIn, request: Request, principal: AgentPrincipal = Depends(agent_principal)):
    """长轮询领取（≤ AGENT_CLAIM_MAX_WAIT_SECONDS）。等待期间不持有数据库连接：
    每次检查在线程池里单独开关会话，两次检查之间 asyncio.sleep。

    3.0.x（协议 6.4）：请求带 ``want_commands=true`` 时响应另带 ``commands``（与心跳同一套），
    出现 Agent 没见过（不在 ``seen_commands`` 里）的指令即提前返回；运行的 desired_state 变化时
    本进程内挂起的长轮询被立即唤醒（agent_wake），其他 API 副本上的靠 AGENT_CLAIM_POLL_INTERVAL_SECONDS 轮询兜底。
    want_commands 时排空不提前返回（照常等指令，响应 drain=true）。旧 Agent 不带该字段，行为不变。"""
    _check_protocol_header(request)
    svc.check_version(_header_version(request))
    wait = max(0, min(int(data.wait_s), int(settings.AGENT_CLAIM_MAX_WAIT_SECONDS)))
    interval = max(0.05, float(settings.AGENT_CLAIM_POLL_INTERVAL_SECONDS))
    deadline = time.monotonic() + wait
    holding = [(h.run_id, h.attempt, h.worker_id or "w0") for h in data.holding]
    want = bool(data.want_commands)
    seen = list(data.seen_commands or [])
    waiter = agent_wake.register(principal.server_id)
    try:
        while True:
            waiter[1].clear()  # 先清再查：查库之后到来的唤醒不会丢
            result = await run_in_threadpool(svc.claim_once, SessionLocal, principal.server_id,
                                             data.slots_free, holding, want_commands=want, seen_commands=seen)
            new_commands = result.pop("_new_commands", False)
            if result["run"] is not None or new_commands or (result["drain"] and not want):
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result
            await _sleep_or_wake(min(interval, remaining), waiter[1])
            if await request.is_disconnected():
                return result
    finally:
        agent_wake.unregister(principal.server_id, waiter)


async def _sleep_or_wake(seconds: float, wake: asyncio.Event) -> None:
    """等 seconds 秒（_sleep，测试可替换），期间被 agent_wake 唤醒则提前结束"""
    if wake.is_set():
        return
    sleeper = asyncio.ensure_future(_sleep(seconds))
    waker = asyncio.ensure_future(wake.wait())
    try:
        await asyncio.wait({sleeper, waker}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for fut in (sleeper, waker):
            if not fut.done():
                fut.cancel()


# ==================== 代码包 ====================

@router.get("/artifacts/{sha256}")
@requires(AGENT_TOKEN)
def download_artifact(sha256: str, request: Request, principal: AgentPrincipal = Depends(agent_principal),
                      db: Session = Depends(get_db)):
    """代码包（tar.gz）。支持 Range / If-Range；ETag 为代码包摘要（未压缩 tar 流的 sha256）。"""
    path = svc.artifact_for_server(db, principal.server_id, sha256)
    etag = f'"{sha256}"'
    if request.headers.get("If-None-Match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return FileResponse(str(path), media_type="application/gzip", filename=f"{sha256}.tar.gz",
                        headers={"ETag": etag, "X-Artifact-Sha256": sha256, "Accept-Ranges": "bytes"})


# ==================== 事件与日志 ====================

@router.post("/runs/{run_id}/events")
@no_audit(_NO_AUDIT)
@requires(AGENT_TOKEN)
def post_events(run_id: int, data: EventsIn, principal: AgentPrincipal = Depends(agent_principal),
                db: Session = Depends(get_db)):
    events = [e.model_dump() for e in data.events]
    return svc.post_events(db, principal.server_id, run_id, data.attempt, events, worker_id=data.worker_id)


def _append_logs(server_id, run_id, attempt, offset, body, worker_id=None):
    db = SessionLocal()
    try:
        return svc.append_logs(db, server_id, run_id, attempt, offset, body, worker_id=worker_id)
    finally:
        db.close()


@router.put("/runs/{run_id}/logs")
@no_audit(_NO_AUDIT)
@requires(AGENT_TOKEN)
async def put_logs(run_id: int, request: Request, attempt: int = Query(..., ge=1), offset: int = Query(..., ge=0),
                   worker_id: Optional[str] = Query(None, max_length=64),
                   principal: AgentPrincipal = Depends(agent_principal)):
    """日志分块（请求体为原始字节，Content-Type: application/octet-stream）。
    分布式运行用 worker_id 查询参数指定 worker（缺省 w0）。"""
    limit = settings.AGENT_LOG_CHUNK_MAX_BYTES
    length = request.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > limit:
        raise AgentError(413, "log_chunk_too_large", f"单次最多 {limit} 字节", max_bytes=limit)
    body = await request.body()
    return await run_in_threadpool(_append_logs, principal.server_id, run_id, attempt, offset, body, worker_id)


# ==================== 发布包 ====================

@router.get("/releases/{version}")
@requires(AGENT_TOKEN)
def get_release(version: str, principal: AgentPrincipal = Depends(agent_principal)):
    """P2：返回仓库里 agent/crawlo_agent_v1.py 的当前文件（version 为 latest 或与其 AGENT_VERSION 相同）"""
    latest = svc.latest_agent_version()
    if latest is None or not svc.AGENT_SCRIPT.is_file():
        raise AgentError(404, "release_not_found", "服务端没有可用的 Agent 发布包")
    if version not in ("latest", latest):
        raise AgentError(404, "release_not_found", f"没有版本 {version}（当前 {latest}）", latest_agent_version=latest)
    import hashlib
    digest = hashlib.sha256(svc.AGENT_SCRIPT.read_bytes()).hexdigest()
    return FileResponse(str(svc.AGENT_SCRIPT), media_type="text/x-python", filename="crawlo_agent_v1.py",
                        headers={"ETag": f'"{digest}"', "X-Release-Version": latest, "X-Release-Sha256": digest})

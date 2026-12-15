"""
Server（服务器）API 路由

V3 P2（计划 4.4、6.4）：服务器与节点合并后的唯一"机器"入口。
- 读：``node:read``（任意团队），只能看到共享服务器（team_id 为空）与自己团队的服务器；
- 写：``platform:nodes``（平台管理员）；
- 管理通道 ``/access``、安装 / 升级 / 诊断作业 ``/agent/*``、``/jobs``、一行安装命令 ``/agent/install-command``；
- 人设状态 ``PATCH /servers/{id}/admin``（admin_state / slots_total / labels / team_id）。
"""

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import AuditContext, audit_action, get_audit
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import require
from app.core.permissions import Perm, Principal, as_principal, requires
from app.models import Server, ServerJob
from app.services.server_service import ServerService

router = APIRouter(prefix="/servers", tags=["服务器"])


# ==================== Schemas ====================

class ServerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    host: str = Field(..., min_length=1, max_length=256)
    region: Optional[str] = None
    labels: Optional[Dict[str, str]] = None
    description: Optional[str] = None
    team_id: Optional[int] = None
    slots_total: int = Field(0, ge=0, le=1024)


class ServerUpdate(BaseModel):
    name: Optional[str] = None
    host: Optional[str] = None
    region: Optional[str] = None
    labels: Optional[Dict[str, str]] = None
    description: Optional[str] = None


class ServerAdminUpdate(BaseModel):
    """人设字段：只给出要改的键；team_id 显式为 null 表示改为全平台共享"""
    admin_state: Optional[str] = None
    slots_total: Optional[int] = Field(None, ge=0, le=1024)
    labels: Optional[Dict[str, str]] = None
    team_id: Optional[int] = None


class ServerChannelCreate(BaseModel):
    """在服务器下创建旧执行通道（弃用，LEGACY_EXECUTORS 关闭时拒绝）"""

    name: str
    connect_type: str = "ssh"  # ssh / docker / agent
    port: Optional[int] = None
    ssh_user: Optional[str] = "root"
    ssh_pwd: Optional[str] = None
    ssh_key: Optional[str] = None
    docker_host: Optional[str] = None


class AccessIn(BaseModel):
    """管理通道（SSH）。secret 不传 = 保持原值；传空串 = 清除。"""
    host: Optional[str] = Field(None, max_length=256)
    port: Optional[int] = Field(None, ge=1, le=65535)
    user: Optional[str] = Field(None, max_length=64)
    auth_type: Optional[str] = None  # password | key
    secret: Optional[str] = None
    reset_fingerprint: bool = False


class AgentJobIn(BaseModel):
    server_url: Optional[str] = Field(None, description="Agent 连接的控制面地址；空 = AGENT_PUBLIC_URL 或本次请求的地址")
    stop_legacy: bool = Field(False, description="安装后停用旧 Agent 服务（crawlo-agent）")


class InstallCommandIn(BaseModel):
    server_url: Optional[str] = None
    ttl_seconds: Optional[int] = Field(default=None, ge=60, le=7 * 86400)


class AgentBatchDeployRequest(BaseModel):
    """批量安装 Agent v1（每台创建一个后台安装作业）"""

    server_ids: List[int]
    server_url: Optional[str] = None


class EnrollTokenIn(BaseModel):
    ttl_seconds: Optional[int] = Field(default=None, ge=60, le=7 * 86400)


# ==================== 工具 ====================

def _visible_team_ids(db, principal) -> Optional[set]:
    p = as_principal(principal, db)
    # platform:nodes 看全部团队的服务器；其余只看共享服务器与自己团队（node:read）的服务器
    return None if p.has(Perm.PLATFORM_NODES) else (p.team_ids_with(Perm.NODE_READ) or set())


def _get_visible(db, principal, server_id: int) -> Server:
    """看不见（属于别的团队）与不存在同样 404"""
    server = db.query(Server).filter(Server.id == server_id).first()
    teams = _visible_team_ids(db, principal)
    if server is None or (teams is not None and server.team_id is not None and server.team_id not in teams):
        raise HTTPException(status_code=404, detail="服务器不存在")
    return server


def _get_or_404(db, server_id: int) -> Server:
    server = db.query(Server).filter(Server.id == server_id).first()
    if server is None:
        raise HTTPException(status_code=404, detail="服务器不存在")
    return server


def _server_url(request: Request, given: Optional[str]) -> str:
    from app.services.agent_deploy_service import normalize_server_url
    raw = given or settings.AGENT_PUBLIC_URL or str(request.base_url)
    try:
        return normalize_server_url(raw)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _job_out(job: ServerJob, with_log: bool = True) -> Dict[str, Any]:
    data = {
        "id": job.id,
        "server_id": job.server_id,
        "type": job.type,
        "status": job.status,
        "message": job.message,
        "params": job.params,
        "created_by": job.created_by,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }
    if with_log:
        data["log"] = job.log or ""
    return data


def _create_job(db, server: Server, job_type: str, params: dict, principal) -> ServerJob:
    from app.services.agent_deploy_service import create_job
    try:
        return create_job(db, server, job_type, params, getattr(principal, "id", None))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


def _start_after_commit(job_id: int) -> None:
    from app.services.agent_deploy_service import start_job
    start_job(job_id)


# ==================== 服务器 ====================

@router.post("/batch-deploy-agent")
@audit_action("server.agent.install", "server")
@requires(Perm.PLATFORM_NODES)
async def batch_deploy_agent(
    data: AgentBatchDeployRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """批量安装 Agent v1：每台服务器创建一个后台安装作业，立即返回作业 ID（不再同步等待，修 N7）"""
    server_url = _server_url(request, data.server_url)
    results, started = [], []
    for server_id in data.server_ids:
        server = db.query(Server).filter(Server.id == server_id).first()
        if not server:
            results.append({"server_id": server_id, "success": False, "message": "服务器不存在", "job_id": None})
            continue
        from app.services.agent_deploy_service import create_job
        try:
            job = create_job(db, server, "install", {"server_url": server_url},
                             getattr(current_user, "id", None))
        except ValueError as e:
            results.append({"server_id": server_id, "server_name": server.name, "success": False,
                            "message": str(e), "job_id": None})
            continue
        started.append(job.id)
        results.append({"server_id": server_id, "server_name": server.name, "success": True,
                        "message": f"已创建安装作业 #{job.id}", "job_id": job.id})
    db.commit()
    for job_id in started:
        _start_after_commit(job_id)
    return {"results": results}


@router.post("")
@audit_action("server.create", "server")
@requires(Perm.PLATFORM_NODES)
async def create_server(
    data: ServerCreate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """创建服务器（随后可生成注册令牌 / 配置管理通道安装 Agent v1）"""
    try:
        service = ServerService(db)
        server = service.create_server(
            name=data.name.strip(),
            host=data.host.strip(),
            region=data.region,
            labels=data.labels,
            description=data.description,
            team_id=data.team_id,
            slots_total=data.slots_total,
        )
        return service.serialize_server(server)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("")
@requires(Perm.NODE_READ, Perm.PLATFORM_NODES)
async def list_servers(
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    admin_state: Optional[str] = None,
    agent_state: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.NODE_READ)),
):
    """服务器列表（分页 + 关键字 + 状态筛选；非管理员只看到共享服务器与本团队服务器）"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    service = ServerService(db)
    status_value = None
    if status:
        from app.models import ServerStatus
        try:
            status_value = ServerStatus(status)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"未知的状态：{status}")
    servers, total = service.get_servers(
        status=status_value,
        keyword=keyword,
        skip=skip,
        limit=limit,
        team_ids=_visible_team_ids(db, current_user),
        admin_state=admin_state,
        agent_state=agent_state,
    )
    return {
        "total": total,
        "items": service.serialize_many(servers),
        "skip": skip,
        "limit": limit,
    }


@router.get("/{server_id}")
@requires(Perm.NODE_READ, Perm.PLATFORM_NODES)
async def get_server(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.NODE_READ)),
):
    """服务器详情"""
    server = _get_visible(db, current_user, server_id)
    return ServerService(db).serialize_server(server)


@router.put("/{server_id}")
@audit_action("server.update", "server")
@requires(Perm.PLATFORM_NODES)
async def update_server(
    server_id: int,
    data: ServerUpdate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """更新服务器基本信息"""
    try:
        service = ServerService(db)
        server = service.update_server(
            server_id,
            name=data.name,
            region=data.region,
            labels=data.labels,
            description=data.description,
            host=data.host,
        )
        if not server:
            raise HTTPException(status_code=404, detail="服务器不存在")
        return service.serialize_server(server)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/{server_id}/admin")
@audit_action("server.admin", "server")
@requires(Perm.PLATFORM_NODES)
async def update_server_admin(
    server_id: int,
    data: ServerAdminUpdate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
    audit: AuditContext = Depends(get_audit),
):
    """设置人设状态与容量：admin_state（active / draining / maintenance / disabled）、slots_total、labels、team_id。

    disabled 会吊销 Agent 的节点令牌（之后需要重新生成注册令牌并注册）。健康检查与心跳不会覆盖这些字段。"""
    fields = data.model_dump(exclude_unset=True)
    service = ServerService(db)
    server = _get_or_404(db, server_id)
    before = {k: getattr(server, k) for k in fields}
    try:
        server = service.update_admin(server_id, fields)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit.log(resource=server, changes={k: {"from": before[k], "to": getattr(server, k)} for k in fields})
    db.commit()
    return service.serialize_server(server)


@router.delete("/{server_id}")
@audit_action("server.delete", "server")
@requires(Perm.PLATFORM_NODES)
async def delete_server(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """删除服务器：有活跃运行或调度指向它时拒绝（409）；历史运行外键置空并保留名称快照"""
    try:
        service = ServerService(db)
        if not service.delete_server(server_id):
            raise HTTPException(status_code=404, detail="服务器不存在")
        return {"message": "服务器已删除", "id": server_id}
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/{server_id}/probe")
@audit_action("server.probe", "server")
@requires(Perm.PLATFORM_NODES)
async def probe_server(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """重新探测服务器（已注册 Agent v1 的只按心跳聚合；探测在线程里执行，不阻塞事件循环）"""
    try:
        service = ServerService(db)
        return await asyncio.to_thread(service.probe_server, server_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/{server_id}/maintenance")
@audit_action("server.maintenance", "server")
@requires(Perm.PLATFORM_NODES)
async def enter_maintenance(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """服务器进入维护（admin_state=maintenance；旧通道一并置维护）"""
    service = ServerService(db)
    if not service.enter_maintenance(server_id):
        raise HTTPException(status_code=404, detail="服务器不存在")
    return {"message": "服务器已进入维护模式", "id": server_id}


@router.post("/{server_id}/recover")
@audit_action("server.recover", "server")
@requires(Perm.PLATFORM_NODES)
async def exit_maintenance(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """服务器退出维护（admin_state=active；重新探测旧通道并聚合状态）"""
    service = ServerService(db)
    if not service.exit_maintenance(server_id):
        raise HTTPException(status_code=404, detail="服务器不存在")
    return {"message": "服务器已退出维护模式", "id": server_id}


@router.post("/{server_id}/enroll-token")
@audit_action("server.agent.enroll_token", "server")
@requires(Perm.PLATFORM_NODES)
async def create_enroll_token(
    server_id: int,
    data: Optional[EnrollTokenIn] = None,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
    audit: AuditContext = Depends(get_audit),
):
    """为服务器生成 Agent 注册令牌（Agent 协议 v1 的 POST /api/agent/v1/enroll 使用）。

    明文只在本次响应里返回；默认 AGENT_ENROLL_TOKEN_TTL_SECONDS（1 小时）有效；
    再次生成会让之前未使用的注册令牌失效。已注册的服务器重新注册后，旧 Agent 的节点令牌失效。
    停用（disabled）的服务器不能生成。
    """
    from app.services.agent_v1 import issue_enroll_token

    server = _get_or_404(db, server_id)
    if server.admin_state == "disabled":
        raise HTTPException(status_code=409, detail="服务器已停用，请先改为 active 再注册 Agent")
    token, expires = issue_enroll_token(db, server, data.ttl_seconds if data else None)
    audit.log(resource=server, detail=f"expires_at={expires.isoformat()}")
    db.commit()
    return {
        "server_id": server.id,
        "enroll_token": token,
        "expires_at": expires.isoformat(),
        "enroll_path": "/api/agent/v1/enroll",
    }


# ==================== 管理通道（server_access） ====================

@router.get("/{server_id}/access")
@requires(Perm.PLATFORM_NODES)
async def get_access(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """管理通道配置（不回显口令 / 私钥，只给 has_secret）"""
    server = _get_or_404(db, server_id)
    service = ServerService(db)
    return service.serialize_access(service.get_access(server_id), server)


@router.put("/{server_id}/access")
@audit_action("server.access.update", "server")
@requires(Perm.PLATFORM_NODES)
async def put_access(
    server_id: int,
    data: AccessIn,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
    audit: AuditContext = Depends(get_audit),
):
    """新建或修改管理通道（SSH，只用于安装 / 升级 / 诊断 Agent，不执行任务）"""
    server = _get_or_404(db, server_id)
    service = ServerService(db)
    fields = data.model_dump(exclude_unset=True)
    try:
        access = service.upsert_access(server, fields)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit.log(resource=server, detail="secret=updated" if "secret" in fields else None,
              changes={k: {"to": v} for k, v in fields.items() if k != "secret"})
    db.commit()
    return service.serialize_access(access, server)


@router.delete("/{server_id}/access")
@audit_action("server.access.delete", "server")
@requires(Perm.PLATFORM_NODES)
async def delete_access(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    _get_or_404(db, server_id)
    service = ServerService(db)
    access = service.get_access(server_id)
    if access is None:
        raise HTTPException(status_code=404, detail="没有配置管理通道")
    db.delete(access)
    db.commit()
    return {"message": "管理通道已删除"}


# ==================== Agent 安装 / 升级 / 诊断（后台作业） ====================

async def _agent_job(job_type: str, server_id: int, data: Optional[AgentJobIn], request: Request, db, principal):
    server = _get_or_404(db, server_id)
    if job_type == "install" and server.admin_state == "disabled":
        raise HTTPException(status_code=409, detail="服务器已停用，请先改为 active 再安装 Agent")
    data = data or AgentJobIn()
    params = {"server_url": _server_url(request, data.server_url)}
    if job_type == "install" and data.stop_legacy:
        params["stop_legacy"] = True
    job = _create_job(db, server, job_type, params, principal)
    db.commit()
    _start_after_commit(job.id)
    db.refresh(job)
    return _job_out(job)


@router.post("/{server_id}/agent/install", status_code=202)
@audit_action("server.agent.install", "server")
@requires(Perm.PLATFORM_NODES)
async def install_agent(server_id: int, request: Request, data: Optional[AgentJobIn] = None,
                        db: Session = Depends(get_db),
                        current_user: Principal = Depends(require(Perm.PLATFORM_NODES))):
    """经管理通道安装 Agent v1（后台作业）：生成注册令牌 → 上传 → systemd（专用用户、KillMode=process）→ 等待 hello"""
    return await _agent_job("install", server_id, data, request, db, current_user)


@router.post("/{server_id}/agent/upgrade", status_code=202)
@audit_action("server.agent.upgrade", "server")
@requires(Perm.PLATFORM_NODES)
async def upgrade_agent(server_id: int, request: Request, data: Optional[AgentJobIn] = None,
                        db: Session = Depends(get_db),
                        current_user: Principal = Depends(require(Perm.PLATFORM_NODES))):
    """升级 Agent v1（后台作业）：上传当前版本 → systemctl restart → 等待新的 hello"""
    return await _agent_job("upgrade", server_id, data, request, db, current_user)


@router.post("/{server_id}/agent/diagnose", status_code=202)
@audit_action("server.agent.diagnose", "server")
@requires(Perm.PLATFORM_NODES)
async def diagnose_agent(server_id: int, request: Request, data: Optional[AgentJobIn] = None,
                         db: Session = Depends(get_db),
                         current_user: Principal = Depends(require(Perm.PLATFORM_NODES))):
    """诊断（后台作业）：服务状态、最近日志、Python、目录、到控制面的连通性"""
    return await _agent_job("diagnose", server_id, data, request, db, current_user)


@router.post("/{server_id}/agent/install-command")
@audit_action("server.agent.install_command", "server")
@requires(Perm.PLATFORM_NODES)
async def agent_install_command(
    server_id: int,
    request: Request,
    data: Optional[InstallCommandIn] = None,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
    audit: AuditContext = Depends(get_audit),
):
    """一行安装命令（没有 SSH 管理通道时，在目标机器上以 root 执行）。命令里带一次性注册令牌，只返回这一次。"""
    from app.services.agent_deploy_service import agent_script_info, install_script_url, one_line_command
    from app.services.agent_v1 import issue_enroll_token

    server = _get_or_404(db, server_id)
    if server.admin_state == "disabled":
        raise HTTPException(status_code=409, detail="服务器已停用，请先改为 active 再安装 Agent")
    data = data or InstallCommandIn()
    url = _server_url(request, data.server_url)
    token, expires = issue_enroll_token(db, server, data.ttl_seconds)
    audit.log(resource=server, detail=f"expires_at={expires.isoformat()}")
    db.commit()
    info = agent_script_info()
    return {
        "server_id": server.id,
        "command": one_line_command(url, token),
        "enroll_token": token,
        "expires_at": expires.isoformat(),
        "script_url": install_script_url(url),
        "agent_available": info is not None,
        "agent_version": info["version"] if info else None,
    }


@router.get("/{server_id}/jobs")
@requires(Perm.PLATFORM_NODES)
async def list_jobs(
    server_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """作业列表（最近的在前；不含日志，日志见作业详情）"""
    _get_or_404(db, server_id)
    limit = max(1, min(int(limit or 20), 100))
    jobs = (db.query(ServerJob).filter(ServerJob.server_id == server_id)
            .order_by(ServerJob.id.desc()).limit(limit).all())
    return {"total": len(jobs), "items": [_job_out(j, with_log=False) for j in jobs]}


@router.get("/{server_id}/jobs/{job_id}")
@requires(Perm.PLATFORM_NODES)
async def get_job(
    server_id: int,
    job_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    job = db.query(ServerJob).filter(ServerJob.id == job_id, ServerJob.server_id == server_id).first()
    if job is None:
        raise HTTPException(status_code=404, detail="作业不存在")
    return _job_out(job)


# ==================== 旧通道（弃用） ====================

@router.get("/{server_id}/nodes")
@requires(Perm.NODE_READ, Perm.PLATFORM_NODES)
async def list_server_nodes(
    server_id: int,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.NODE_READ)),
):
    """服务器下的旧执行通道列表（弃用）"""
    _get_visible(db, current_user, server_id)
    service = ServerService(db)
    nodes = service.get_server_nodes(server_id)
    return [
        {
            "id": n.id,
            "name": n.name,
            "connect_type": n.connect_type,
            "status": n.status.value if hasattr(n.status, "value") else n.status,
            "host": n.host,
            "port": n.port,
            "os_type": n.os_type,
            "cpu_cores": n.cpu_cores,
            "memory_total": n.memory_total,
            "cpu_usage": float(n.cpu_usage) if n.cpu_usage is not None else 0,
            "memory_usage": float(n.memory_usage) if n.memory_usage is not None else 0,
            "agent_version": n.agent_version,
            "agent_status": n.agent_status,
            "last_heartbeat": n.last_heartbeat,
        }
        for n in nodes
    ]


@router.post("/{server_id}/nodes")
@audit_action("server.node.create", "server")
@requires(Perm.PLATFORM_NODES)
async def create_server_node(
    server_id: int,
    data: ServerChannelCreate,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(require(Perm.PLATFORM_NODES)),
):
    """在服务器下创建旧执行通道（弃用；LEGACY_EXECUTORS=false 时拒绝）"""
    from app.services.run_service import LEGACY_DISABLED_MESSAGE, legacy_executors_enabled
    if not legacy_executors_enabled():
        raise HTTPException(status_code=400, detail=LEGACY_DISABLED_MESSAGE)
    service = ServerService(db)
    server = service.get_server(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="服务器不存在")

    from app.services.node_service import NodeService
    try:
        node_service = NodeService(db)
        node = node_service.create_node(
            name=data.name,
            host=server.host,
            port=data.port or (22 if data.connect_type == "ssh" else 2375),
            connect_type=data.connect_type,
            ssh_host=server.host,
            ssh_port=data.port or 22,
            ssh_user=data.ssh_user or "root",
            ssh_pwd=data.ssh_pwd,
            ssh_key=data.ssh_key,
            docker_host=data.docker_host,
        )
        node.server_id = server_id
        db.commit()
        db.refresh(node)

        service.aggregate_server_status(server)
        return {
            "id": node.id,
            "name": node.name,
            "connect_type": node.connect_type,
            "server_id": server_id,
            # 旧 Agent 令牌只在此返回一次（库里只存哈希）
            "agent_token": getattr(node, "plain_agent_token", None),
            "status": node.status.value if hasattr(node.status, "value") else node.status,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

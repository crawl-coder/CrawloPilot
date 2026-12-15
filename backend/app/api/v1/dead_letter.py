"""死信管理 API（V3 P4，计划 6.3，前缀 /api/v1/dead-letter）

权限（沿用现有权限码）：
- 读（streams / messages）：集群连接所属团队的 task:read（平台级连接需要 platform:credentials，仅管理员）；
- 重试（POST /retry）：task:run（运行 / 停止 / 重试任务）；
- 丢弃（DELETE /messages）：task:delete。
集群连接通过 cluster_connection_id 指定；Redis 地址从 cluster_connection 解密解析，不落日志、不回显。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import AuditContext, audit_action, get_audit
from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.permissions import Perm, Principal, authorize, mark_denied, requires
from app.models import ClusterConnection
from app.services import cluster_service, dead_letter_service as svc

router = APIRouter(prefix="/dead-letter", tags=["死信管理"])


class RetryIn(BaseModel):
    cluster_connection_id: Optional[int] = None
    team_id: Optional[int] = None
    project: str
    spider: Optional[str] = None
    ids: Optional[List[str]] = Field(default=None, max_length=1000)
    all: bool = False
    limit: int = Field(default=100, ge=1, le=1000)


class DiscardIn(BaseModel):
    cluster_connection_id: Optional[int] = None
    team_id: Optional[int] = None
    project: str
    spider: Optional[str] = None
    ids: Optional[List[str]] = Field(default=None, max_length=1000)
    all: bool = False
    limit: int = Field(default=100, ge=1, le=1000)


def _get_connection(db: Session, principal: Principal, conn_id: int, perm: str) -> ClusterConnection:
    conn = db.query(ClusterConnection).filter(ClusterConnection.id == conn_id).first()
    if conn is None:
        raise HTTPException(status_code=404, detail="集群连接不存在")
    if conn.team_id is None:
        if not principal.has(Perm.PLATFORM_CREDENTIALS):
            mark_denied(principal, Perm.PLATFORM_CREDENTIALS, None, ("cluster_connection", conn_id))
            raise HTTPException(status_code=404, detail="集群连接不存在")
        authorize(principal, Perm.PLATFORM_CREDENTIALS, resource=("cluster_connection", conn_id))
    else:
        if not principal.permissions(conn.team_id):
            mark_denied(principal, perm, conn.team_id, ("cluster_connection", conn_id))
            raise HTTPException(status_code=404, detail="集群连接不存在")
        authorize(principal, perm, conn.team_id, resource=("cluster_connection", conn_id))
        principal.audit_state["team_id"] = conn.team_id
    if not conn.is_active:
        raise HTTPException(status_code=409, detail="集群连接已停用")
    return conn


def _resolve_connection(db: Session, principal: Principal, conn_id: Optional[int], team_id: Optional[int],
                        perm: str) -> ClusterConnection:
    """指定 cluster_connection_id，或按 team_id 取该团队启用的默认集群连接。"""
    if conn_id is not None:
        return _get_connection(db, principal, int(conn_id), perm)
    if team_id is None:
        raise HTTPException(status_code=400, detail="必须指定集群连接（cluster_connection_id）或团队（team_id）")
    try:
        tid = int(team_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="team_id 必须是整数")
    if not principal.permissions(tid):
        mark_denied(principal, perm, tid)
        raise HTTPException(status_code=404, detail="团队不存在")
    authorize(principal, perm, tid)
    principal.audit_state["team_id"] = tid
    conn = (db.query(ClusterConnection)
            .filter(ClusterConnection.team_id == tid, ClusterConnection.is_active == True)  # noqa: E712
            .order_by(ClusterConnection.id).first())
    if conn is None:
        raise HTTPException(status_code=404, detail="该团队没有启用的集群连接")
    return conn


def _open_client(db: Session, principal: Principal, conn_id: Optional[int], perm: str,
                 team_id: Optional[int] = None):
    conn = _resolve_connection(db, principal, conn_id, team_id, perm)
    try:
        url = cluster_service.redis_url_for_connection(conn)
    except cluster_service.ClusterConfigError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        client = svc.make_redis_client(url)
    except Exception:
        raise HTTPException(status_code=503, detail="无法创建 Redis 连接（请检查集群连接配置）")
    return conn, client


def _redis_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.DeadLetterError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        name = e.__class__.__name__
        if "ResponseError" in name or "No such key" in str(e) or "NOGROUP" in str(e):
            raise HTTPException(status_code=400, detail="Redis 操作失败（请检查项目名 / 爬虫名）")
        raise HTTPException(status_code=502, detail="无法访问 Redis（请检查集群连接与网络）")


def _close(client) -> None:
    try:
        client.close()
    except Exception:
        try:
            client.aclose()
        except Exception:
            pass


@router.get("/streams")
@requires(Perm.TASK_READ, Perm.PLATFORM_CREDENTIALS)
async def list_streams(
    cluster_connection_id: Optional[int] = Query(None, description="集群连接 ID；省略时必须给 team_id"),
    team_id: Optional[int] = Query(None, description="团队 ID（取该团队启用的团队级连接）"),
    project: Optional[str] = None,
    spider: Optional[str] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """列出可查的群组（project / spider）与死信 / 任务 / pending 统计"""
    _conn, client = _open_client(db, principal, cluster_connection_id, Perm.TASK_READ, team_id)
    try:
        return _redis_call(svc.list_streams, client, project=project, spider=spider)
    finally:
        _close(client)


@router.get("/messages")
@requires(Perm.TASK_READ, Perm.PLATFORM_CREDENTIALS)
async def list_messages(
    cluster_connection_id: Optional[int] = Query(None, description="集群连接 ID；省略时必须给 team_id"),
    team_id: Optional[int] = Query(None, description="团队 ID"),
    project: str = Query(..., description="Crawlo PROJECT_NAME"),
    spider: Optional[str] = Query(None, description="爬虫名"),
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """分页列死信消息（新 → 旧）：id、URL、重试次数、错误、时间"""
    _conn, client = _open_client(db, principal, cluster_connection_id, Perm.TASK_READ, team_id)
    try:
        return _redis_call(svc.list_messages, client, project, spider, skip=skip, limit=limit)
    finally:
        _close(client)


@router.post("/retry")
@audit_action("dead_letter.retry", "cluster_connection")
@requires(Perm.TASK_RUN, Perm.PLATFORM_CREDENTIALS)
async def retry_messages(
    payload: RetryIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """重投死信到主任务流（与 crawlo dead-letter retry 相同的 Redis 操作）。

    ids 非空时只重投指定消息；否则重投最近 limit 条（等价命令行 --count）。"""
    conn, client = _open_client(db, principal, payload.cluster_connection_id, Perm.TASK_RUN, payload.team_id)
    ids = payload.ids if payload.ids else None
    try:
        result = _redis_call(svc.retry_messages, client, payload.project, payload.spider,
                             ids=ids, limit=payload.limit)
    finally:
        _close(client)
    audit.log(resource_type="cluster_connection", resource_id=str(conn.id), resource_name=conn.name,
              team_id=conn.team_id, changes=None,
              detail=f"dead_letter.retry project={payload.project} spider={payload.spider} "
                     f"moved={result.get('moved')}")
    db.commit()
    return result


@router.delete("/messages")
@audit_action("dead_letter.discard", "cluster_connection")
@requires(Perm.TASK_DELETE, Perm.PLATFORM_CREDENTIALS)
async def discard_messages(
    payload: DiscardIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """丢弃死信（从死信流删除，不重新入队）"""
    conn, client = _open_client(db, principal, payload.cluster_connection_id, Perm.TASK_DELETE, payload.team_id)
    ids = payload.ids if payload.ids else None
    try:
        result = _redis_call(svc.discard_messages, client, payload.project, payload.spider,
                             ids=ids, limit=payload.limit)
    finally:
        _close(client)
    audit.log(resource_type="cluster_connection", resource_id=str(conn.id), resource_name=conn.name,
              team_id=conn.team_id, changes=None,
              detail=f"dead_letter.discard project={payload.project} spider={payload.spider} "
                     f"deleted={result.get('deleted')}")
    db.commit()
    return result

"""集群连接管理 API（V3 P4，计划 4.3 / 6.3）

- 团队级（team_id 非空）Redis 连接：读需要 credential:read，写（创建 / 修改 / 删除）需要 credential:write；
  跨团队 / 不可见一律 404，看得见但无权限 403。
- 平台级（team_id 为空）Redis 连接：需要 platform:credentials（只有平台管理员），普通成员不可见（404）。
- Redis 地址用 core.crypto 的 Fernet 加密落库（redis_url_enc）；所有接口脱敏：
  只返回 has_url、host、port、has_password / tls，不回显明文或密文。
- 仍被运行记录引用的连接不允许删除（返回 409，可改为停用），避免历史运行与死信入口失去关联。
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.access import ensure_team_permission
from app.core.audit import AuditContext, audit_action, get_audit
from app.core.crypto import decrypt_text, encrypt_text
from app.core.database import get_db
from app.core.dependencies import get_principal
from app.core.permissions import Perm, Principal, authorize, mark_denied, requires
from app.models import ClusterConnection, TaskInstance
from app.services.cluster_service import parse_redis_endpoint, validate_redis_url

router = APIRouter(prefix="/cluster-connections", tags=["集群连接"])


class ClusterConnectionCreate(BaseModel):
    name: str
    redis_url: str
    description: Optional[str] = None
    team_id: Optional[int] = None  # 空 = 平台级
    is_active: bool = True


class ClusterConnectionUpdate(BaseModel):
    name: Optional[str] = None
    redis_url: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None


class ClusterConnectionOut(BaseModel):
    id: int
    team_id: Optional[int] = None
    name: str
    description: Optional[str] = None
    is_active: bool = True
    has_url: bool = True
    host: Optional[str] = None
    port: Optional[int] = None
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def _clean_name(name: Any) -> str:
    value = str(name or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="连接名称不能为空")
    if len(value) > 128:
        raise HTTPException(status_code=400, detail="连接名称过长（上限 128）")
    if any(ord(c) < 0x20 for c in value):
        raise HTTPException(status_code=400, detail="连接名称不能包含控制字符")
    return value


def _to_out(conn: ClusterConnection) -> ClusterConnectionOut:
    url = decrypt_text(conn.redis_url_enc) if conn.redis_url_enc else None
    ep = parse_redis_endpoint(url)
    return ClusterConnectionOut(
        id=conn.id,
        team_id=conn.team_id,
        name=conn.name,
        description=conn.description,
        is_active=bool(conn.is_active),
        has_url=bool(conn.redis_url_enc),
        host=ep["host"],
        port=ep["port"],
        created_by=conn.created_by,
        created_at=conn.created_at,
        updated_at=conn.updated_at,
    )


def _check_scope(db: Session, principal: Principal, team_id: Optional[int], write: bool) -> None:
    if team_id is None:
        perm = Perm.PLATFORM_CREDENTIALS
        if not principal.has(perm):
            mark_denied(principal, perm, None, ("cluster_connection", None))
            raise HTTPException(status_code=404, detail="集群连接不存在")
        authorize(principal, perm)
        return
    perm = Perm.CREDENTIAL_WRITE if write else Perm.CREDENTIAL_READ
    ensure_team_permission(db, principal, team_id, perm)


def _get_connection_for_user(db: Session, principal: Principal, conn_id: int, write: bool) -> ClusterConnection:
    conn = db.query(ClusterConnection).filter(ClusterConnection.id == conn_id).first()
    if conn is None:
        raise HTTPException(status_code=404, detail="集群连接不存在")
    if conn.team_id is None:
        if not principal.has(Perm.PLATFORM_CREDENTIALS):
            mark_denied(principal, Perm.PLATFORM_CREDENTIALS, None, ("cluster_connection", conn_id))
            raise HTTPException(status_code=404, detail="集群连接不存在")
        authorize(principal, Perm.PLATFORM_CREDENTIALS, resource=("cluster_connection", conn_id))
    else:
        perm = Perm.CREDENTIAL_WRITE if write else Perm.CREDENTIAL_READ
        if not principal.permissions(conn.team_id):
            mark_denied(principal, perm, conn.team_id, ("cluster_connection", conn_id))
            raise HTTPException(status_code=404, detail="集群连接不存在")
        authorize(principal, perm, conn.team_id, resource=("cluster_connection", conn_id))
        principal.audit_state["team_id"] = conn.team_id
    return conn


def _find_by_name(db: Session, team_id: Optional[int], name: str, exclude_id: Optional[int] = None):
    q = db.query(ClusterConnection).filter(ClusterConnection.name == name)
    if team_id is None:
        q = q.filter(ClusterConnection.team_id.is_(None))
    else:
        q = q.filter(ClusterConnection.team_id == team_id)
    if exclude_id is not None:
        q = q.filter(ClusterConnection.id != exclude_id)
    return q.first()


@router.get("", response_model=List[ClusterConnectionOut])
@requires(Perm.CREDENTIAL_READ, Perm.PLATFORM_CREDENTIALS)
async def list_connections(
    team_id: Optional[int] = None,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """集群连接列表（脱敏）。平台级连接只对平台管理员可见；团队级按 credential:read 过滤。"""
    query = db.query(ClusterConnection)
    if team_id is not None:
        _check_scope(db, principal, team_id, write=False)
        query = query.filter(ClusterConnection.team_id == team_id)
    else:
        # 平台级连接：platform:credentials；团队级：有 credential:read 的团队（平台管理员为全部团队）
        team_ids = principal.team_ids_with(Perm.CREDENTIAL_READ)
        with_platform = principal.has(Perm.PLATFORM_CREDENTIALS)
        team_clause = ClusterConnection.team_id.isnot(None) if team_ids is None else \
            ClusterConnection.team_id.in_(sorted(team_ids) or [0])
        query = query.filter(or_(team_clause, ClusterConnection.team_id.is_(None)) if with_platform
                             else team_clause)
    if not include_inactive:
        query = query.filter(ClusterConnection.is_active == True)  # noqa: E712
    rows = query.order_by(ClusterConnection.team_id, ClusterConnection.name, ClusterConnection.id).all()
    return [_to_out(c) for c in rows]


@router.get("/{conn_id}", response_model=ClusterConnectionOut)
@requires(Perm.CREDENTIAL_READ, Perm.PLATFORM_CREDENTIALS)
async def get_connection(
    conn_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    conn = _get_connection_for_user(db, principal, conn_id, write=False)
    return _to_out(conn)


@router.post("", response_model=ClusterConnectionOut, status_code=status.HTTP_201_CREATED)
@audit_action("cluster_connection.create", "cluster_connection")
@requires(Perm.CREDENTIAL_WRITE, Perm.PLATFORM_CREDENTIALS)
async def create_connection(
    payload: ClusterConnectionCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """创建集群连接。team_id 空 = 平台级（仅管理员）；团队级需要 credential:write。"""
    if payload.team_id is not None:
        team = ensure_team_permission(db, principal, payload.team_id, Perm.CREDENTIAL_WRITE)
        team_id = team.id
    else:
        authorize(principal, Perm.PLATFORM_CREDENTIALS)
        team_id = None
    name = _clean_name(payload.name)
    try:
        redis_url = validate_redis_url(payload.redis_url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if _find_by_name(db, team_id, name) is not None:
        raise HTTPException(status_code=400, detail="同作用域下已存在同名集群连接")
    conn = ClusterConnection(
        team_id=team_id,
        name=name,
        redis_url_enc=encrypt_text(redis_url),
        description=payload.description,
        is_active=bool(payload.is_active),
        created_by=principal.user.id,
    )
    db.add(conn)
    db.flush()
    audit.log(resource=conn, team_id=team_id, changes={
        "name": {"from": None, "to": name},
        "team_id": {"from": None, "to": team_id},
        "redis_url": {"from": None, "to": "***"},
    })
    db.commit()
    db.refresh(conn)
    return _to_out(conn)


@router.patch("/{conn_id}", response_model=ClusterConnectionOut)
@audit_action("cluster_connection.update", "cluster_connection")
@requires(Perm.CREDENTIAL_WRITE, Perm.PLATFORM_CREDENTIALS)
async def update_connection(
    conn_id: int,
    payload: ClusterConnectionUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    conn = _get_connection_for_user(db, principal, conn_id, write=True)
    data = payload.model_dump(exclude_unset=True)
    changes: Dict[str, Any] = {}
    if "name" in data and data["name"] is not None:
        new_name = _clean_name(data["name"])
        if new_name != conn.name:
            if _find_by_name(db, conn.team_id, new_name, exclude_id=conn.id):
                raise HTTPException(status_code=400, detail="同作用域下已存在同名集群连接")
            changes["name"] = {"from": conn.name, "to": new_name}
            conn.name = new_name
    if "redis_url" in data and data["redis_url"] is not None:
        try:
            redis_url = validate_redis_url(data["redis_url"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        conn.redis_url_enc = encrypt_text(redis_url)
        changes["redis_url"] = {"from": "***", "to": "***"}
    if "description" in data:
        if data["description"] != conn.description:
            changes["description"] = {"from": conn.description, "to": data["description"]}
        conn.description = data["description"]
    if "is_active" in data and data["is_active"] is not None:
        new_active = bool(data["is_active"])
        if new_active != bool(conn.is_active):
            changes["is_active"] = {"from": bool(conn.is_active), "to": new_active}
        conn.is_active = new_active
    audit.log(resource=conn, team_id=conn.team_id, changes=changes)
    db.commit()
    db.refresh(conn)
    return _to_out(conn)


@router.delete("/{conn_id}")
@audit_action("cluster_connection.delete", "cluster_connection")
@requires(Perm.CREDENTIAL_WRITE, Perm.PLATFORM_CREDENTIALS)
async def delete_connection(
    conn_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    conn = _get_connection_for_user(db, principal, conn_id, write=True)
    used = db.query(TaskInstance.id).filter(TaskInstance.cluster_connection_id == conn.id).first()
    if used is not None:
        raise HTTPException(status_code=409, detail="集群连接被运行记录引用，不能删除（可改为停用）")
    audit.log(resource=conn, team_id=conn.team_id, changes={"name": {"from": conn.name, "to": None}})
    db.delete(conn)
    db.commit()
    return {"message": "删除成功", "id": conn_id}

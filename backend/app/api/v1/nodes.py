"""
节点管理 API 路由（旧执行器节点，弃用，3.1 删除）

LEGACY_EXECUTORS=false（3.0 默认）时：
- 读接口（列表 / 详情）与删除保留：服务器 / 节点页面仍要能列出与删除旧节点（升级待办处理）；
- 新建节点 400；``GET /nodes/{id}/containers``（读旧执行器容器表）弃用，返回空列表并带 ``deprecated: true``。
旧 Agent 令牌库里只存 SHA-256（``node.agent_token_hash``），明文只在创建 / 轮换的响应里返回一次。
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List, Optional, Dict, Any
from datetime import datetime
from pydantic import BaseModel

from app.core.database import get_db
from app.core.dependencies import require
from app.core.audit import audit_action
from app.core.permissions import Perm, requires
from app.models import User, Node, NodeStatus
from app.services.node_service import NodeService
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/nodes", tags=["节点管理"])


# ==================== Pydantic Schemas ====================

class NodeCreate(BaseModel):
    """创建节点请求"""
    name: str
    host: str
    port: int = 22
    connect_type: str = "ssh"  # ssh / agent / docker
    ssh_host: Optional[str] = None
    ssh_port: Optional[int] = 22
    ssh_user: Optional[str] = "root"
    ssh_pwd: Optional[str] = None
    ssh_key: Optional[str] = None
    docker_host: Optional[str] = None
    labels: Optional[Dict[str, str]] = None
    public_ip: Optional[str] = None
    private_ip: Optional[str] = None


class NodeUpdate(BaseModel):
    """更新节点请求"""
    name: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    connect_type: Optional[str] = None
    ssh_host: Optional[str] = None
    ssh_port: Optional[int] = None
    ssh_user: Optional[str] = None
    ssh_pwd: Optional[str] = None
    ssh_key: Optional[str] = None
    labels: Optional[Dict[str, str]] = None
    public_ip: Optional[str] = None
    private_ip: Optional[str] = None


class NodeResponse(BaseModel):
    """节点响应"""
    id: int
    name: str
    host: str
    port: int
    connect_type: str
    ssh_host: Optional[str] = None
    ssh_port: Optional[int] = None
    ssh_user: Optional[str] = None
    status: NodeStatus
    labels: Optional[Dict[str, Any]]
    resources: Optional[Dict[str, Any]]
    os_type: Optional[str] = None
    os_version: Optional[str] = None
    cpu_cores: int = 0
    memory_total: int = 0
    disk_total: int = 0
    cpu_usage: float = 0.0
    memory_usage: float = 0.0
    disk_usage: float = 0.0
    agent_version: Optional[str] = None
    protocol_version: Optional[int] = None
    agent_compatible: Optional[bool] = None  # A7：协议版本是否兼容（protocol_version >= REQUIRED）
    agent_status: str = "offline"
    # 不含 agent_token（S6）：令牌只在创建 Agent 节点 / 轮换令牌时对管理员返回一次
    public_ip: Optional[str] = None
    private_ip: Optional[str] = None
    container_count: int
    last_heartbeat: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True


class NodeCreatedResponse(NodeResponse):
    """创建节点的响应：Agent 节点附带一次性展示的注册令牌"""
    agent_token: Optional[str] = None


class AgentTokenResponse(BaseModel):
    node_id: int
    agent_token: str


class NodeTestResult(BaseModel):
    """节点测试结果"""
    status: str
    message: str
    info: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


LEGACY_NODE_GONE_MESSAGE = ("旧执行器已关闭（LEGACY_EXECUTORS=false）：不再连接旧节点；"
                            "请为服务器安装 Agent v1，旧节点可直接删除（3.1 移除）")


def _require_legacy_or_410() -> None:
    """只服务旧执行器、需要连接旧节点的接口（测试连接 / 健康检查 / 激活）：旧执行器关闭时 410"""
    from app.services.run_service import legacy_executors_enabled
    if not legacy_executors_enabled():
        raise HTTPException(status_code=410, detail=LEGACY_NODE_GONE_MESSAGE)


# ==================== API Endpoints ====================

@router.post("", response_model=NodeCreatedResponse)
@audit_action("node.create", "node")
@requires(Perm.PLATFORM_NODES)
async def create_node(
    node_data: NodeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """
    创建节点
    
    - **name**: 节点名称
    - **host**: 主机地址
    - **port**: Docker API 端口（默认 2375）
    - **docker_host**: Docker socket 路径
    - **labels**: 节点标签

    旧执行器关闭（LEGACY_EXECUTORS=false，3.0 默认）时拒绝新建（400）。
    """
    from app.services.run_service import LEGACY_DISABLED_MESSAGE, legacy_executors_enabled
    if not legacy_executors_enabled():
        raise HTTPException(status_code=400, detail=LEGACY_DISABLED_MESSAGE)
    try:
        node_service = NodeService(db)
        node = node_service.create_node(
            name=node_data.name,
            host=node_data.host,
            port=node_data.port,
            connect_type=node_data.connect_type,
            ssh_host=node_data.ssh_host,
            ssh_port=node_data.ssh_port,
            ssh_user=node_data.ssh_user,
            ssh_pwd=node_data.ssh_pwd,
            ssh_key=node_data.ssh_key,
            docker_host=node_data.docker_host,
            labels=node_data.labels,
            public_ip=node_data.public_ip,
            private_ip=node_data.private_ip
        )
        # 仅此一次对管理员返回 Agent 令牌，之后任何接口都不再返回
        data = NodeResponse.model_validate(node).model_dump()
        data["agent_token"] = getattr(node, "plain_agent_token", None) if node.connect_type == "agent" else None
        return NodeCreatedResponse(**data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"创建节点失败: {str(e)}")


@router.put("/{node_id}", response_model=NodeResponse)
@audit_action("node.update", "node")
@requires(Perm.PLATFORM_NODES)
async def update_node(
    node_id: int,
    node_data: NodeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """
    更新节点信息
    
    - **node_id**: 节点 ID
    """
    try:
        node_service = NodeService(db)
        node = node_service.update_node(
            node_id=node_id,
            name=node_data.name,
            host=node_data.host,
            port=node_data.port,
            connect_type=node_data.connect_type,
            ssh_host=node_data.ssh_host,
            ssh_port=node_data.ssh_port,
            ssh_user=node_data.ssh_user,
            ssh_pwd=node_data.ssh_pwd,
            ssh_key=node_data.ssh_key,
            labels=node_data.labels,
            public_ip=node_data.public_ip,
            private_ip=node_data.private_ip
        )
        
        if not node:
            raise HTTPException(status_code=404, detail="节点不存在")
        
        return node
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新节点失败: {str(e)}")


@router.get("", response_model=List[NodeResponse])
@requires(Perm.NODE_READ)
async def list_nodes(
    status: Optional[NodeStatus] = None,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.NODE_READ))
):
    """获取节点列表"""
    try:
        from app.core.pagination import clamp_pagination
        offset, limit = clamp_pagination(offset, limit, default_limit=100)
        node_service = NodeService(db)
        nodes = node_service.get_nodes(
            status=status,
            limit=limit,
            offset=offset
        )
        # 列表不暴露令牌；计算版本兼容性
        from app.services.agent_service import REQUIRED_PROTOCOL_VERSION
        for n in nodes:
            if n.connect_type == "agent" and n.protocol_version is not None:
                n.agent_compatible = n.protocol_version >= REQUIRED_PROTOCOL_VERSION
        return nodes
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取节点列表失败: {str(e)}")


@router.get("/{node_id}", response_model=NodeResponse)
@requires(Perm.NODE_READ)
async def get_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.NODE_READ))
):
    """获取节点详情"""
    try:
        node_service = NodeService(db)
        node = node_service.get_node(node_id)
        
        if not node:
            raise HTTPException(status_code=404, detail="节点不存在")
        from app.services.agent_service import REQUIRED_PROTOCOL_VERSION
        if node.connect_type == "agent" and node.protocol_version is not None:
            node.agent_compatible = node.protocol_version >= REQUIRED_PROTOCOL_VERSION
        return node
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取节点详情失败: {str(e)}")


@router.post("/{node_id}/agent-token/rotate", response_model=AgentTokenResponse)
@audit_action("node.agent_token.rotate", "node")
@requires(Perm.PLATFORM_NODES)
async def rotate_agent_token(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """轮换 Agent 注册令牌（仅管理员）：新令牌只在本次响应中返回一次（库里只存哈希），旧令牌立即失效。
    用于令牌遗失、或迁移 p5_fixes 回滚后（明文无法恢复）重新配置旧 Agent。"""
    from app.services.node_service import issue_agent_token
    node = db.query(Node).filter(Node.id == node_id).first()
    if not node or node.connect_type != "agent":
        raise HTTPException(status_code=404, detail="Agent 节点不存在")
    token = issue_agent_token(node)
    db.commit()
    return AgentTokenResponse(node_id=node.id, agent_token=token)


@router.post("/{node_id}/test", response_model=NodeTestResult)
@audit_action("node.test", "node")
@requires(Perm.PLATFORM_NODES)
async def test_node_connection(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """
    测试节点连接
    
    - **node_id**: 节点 ID
    """
    _require_legacy_or_410()
    try:
        node_service = NodeService(db)
        result = node_service.test_connection(node_id)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"测试连接失败: {str(e)}")


@router.post("/health-check")
@audit_action("node.health_check", "node")
@requires(Perm.PLATFORM_NODES)
async def check_all_nodes_health(
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """检查所有节点健康状态"""
    _require_legacy_or_410()
    try:
        node_service = NodeService(db)
        results = node_service.check_all_nodes_health()
        return {"results": results}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"健康检查失败: {str(e)}")


@router.post("/{node_id}/drain")
@audit_action("node.drain", "node")
@requires(Perm.PLATFORM_NODES)
async def drain_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """
    排空节点（停止所有容器，准备维护）
    
    - **node_id**: 节点 ID
    """
    try:
        node_service = NodeService(db)
        success = node_service.drain_node(node_id)
        
        if success:
            return {"message": "节点排空成功"}
        else:
            raise HTTPException(status_code=500, detail="节点排空失败")
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"排空节点失败: {str(e)}")


@router.post("/{node_id}/activate")
@audit_action("node.activate", "node")
@requires(Perm.PLATFORM_NODES)
async def activate_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """
    激活节点
    
    - **node_id**: 节点 ID
    """
    _require_legacy_or_410()
    try:
        node_service = NodeService(db)
        node_service.activate_node(node_id)
        return {"message": "节点激活成功"}
    except ValueError as e:
        # 节点不存在
        raise HTTPException(status_code=404, detail=str(e))
    except ConnectionError as e:
        # 节点存在但连接测试失败，返回真实原因
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"激活节点失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"激活节点失败: {str(e)}")


@router.delete("/{node_id}")
@audit_action("node.delete", "node")
@requires(Perm.PLATFORM_NODES)
async def delete_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_NODES))
):
    """
    删除节点（需要先排空）
    
    - **node_id**: 节点 ID
    """
    try:
        node_service = NodeService(db)
        success = node_service.delete_node(node_id)
        
        if success:
            return {"message": "节点删除成功"}
        else:
            raise HTTPException(status_code=404, detail="节点不存在")
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除节点失败: {str(e)}")


@router.get("/{node_id}/containers")
@requires(Perm.NODE_READ)
async def get_node_containers(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.NODE_READ))
):
    """获取节点上的所有容器（弃用，3.1 删除）。

    旧执行器关闭（LEGACY_EXECUTORS=false）时不再读旧容器表，返回空列表并标 ``deprecated: true``。"""
    from app.services.run_service import legacy_executors_enabled
    try:
        node_service = NodeService(db)
        node = node_service.get_node(node_id)
        
        if not node:
            raise HTTPException(status_code=404, detail="节点不存在")
        if not legacy_executors_enabled():
            return {"node_id": node_id, "node_name": node.name, "containers": [], "deprecated": True,
                    "detail": "旧执行器已关闭（LEGACY_EXECUTORS=false），不再提供旧节点容器列表；3.1 删除本接口"}

        containers = node_service.get_node_containers(node_id)
        return {
            "node_id": node_id,
            "node_name": node.name,
            "deprecated": True,
            "containers": [
                {
                    "id": c.id,
                    "container_id": c.container_id,
                    "name": c.name,
                    "status": c.status.value,
                    "image": c.image,
                    "created_at": str(c.created_at)
                }
                for c in containers
            ]
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取容器列表失败: {str(e)}")

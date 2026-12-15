"""
Server（服务器）服务层

V3 P2（计划 4.4、6.4）：服务器与节点合并后，server 是唯一的"机器"实体：
- 人设状态 ``admin_state``（active / draining / maintenance / disabled）由管理员设置，健康检查与心跳都不改它（N3）；
- Agent 状态 ``agent_state`` 由 Agent v1 心跳推导（services/agent_v1）；v1 服务器不再做 TCP 探活，心跳即健康；
- 管理通道 ``server_access``（SSH）只用于安装、升级、诊断 Agent；
- 旧节点（node）作为"旧通道"挂在服务器下，3.0 beta 期间保留（LEGACY_EXECUTORS）。
- 删除：有活跃运行时拒绝；历史运行外键置空并保留名称快照（N6）。
"""

import logging
import socket
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.time_utils import cn_now
from app.models import (
    Container, Deploy, Node, NodeStatus, Schedule, Server, ServerAccess, ServerJob, ServerStatus,
    TaskInstance, TaskStatus, Team,
)

logger = logging.getLogger(__name__)

ADMIN_STATES = ("active", "draining", "maintenance", "disabled")
ACTIVE_RUN_STATUSES = (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.STOPPING)
_LABEL_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:/-")


def is_v1_server(server: Server) -> bool:
    """已注册过 Agent v1（心跳即健康，不做 TCP 探活）"""
    return (server.agent_state or "never_enrolled") != "never_enrolled" or bool(server.token_hash)


def validate_labels(labels: Optional[Dict]) -> Optional[Dict[str, str]]:
    if labels is None:
        return None
    if not isinstance(labels, dict):
        raise ValueError("labels 必须是对象")
    if len(labels) > 50:
        raise ValueError("labels 最多 50 个")
    out = {}
    for k, v in labels.items():
        k = str(k)
        if not k or len(k) > 64 or set(k) - _LABEL_KEY_CHARS:
            raise ValueError(f"标签键不合法：{k!r}（字母、数字、_ . : / -，最长 64）")
        v = "" if v is None else str(v)
        if len(v) > 128:
            raise ValueError(f"标签 {k} 的值过长")
        out[k] = v
    return out


# 计划 5.3 / 决策 5：Agent 无法以双用户运行任务时退化为单用户（任务与 Agent 同权限，能读到节点令牌等
# Agent 可读的文件）。单用户的服务器只能给团队自有，不能设为全平台共享（team_id 为空）。
SINGLE_USER = "single_user"
SINGLE_USER_SHARE_MESSAGE = ("该服务器的 Agent 为单用户隔离（任务与 Agent 同权限运行，任务代码可读取 Agent 可读的文件，"
                             "包括节点令牌），不能设为全平台共享；请指定归属团队，或改用双用户 / Docker 隔离后再共享")


def server_isolation(server: Server) -> Optional[str]:
    """Agent 上报的隔离方式（capabilities.isolation：single_user / dual_user）；未注册或未上报为 None"""
    caps = server.capabilities if isinstance(server.capabilities, dict) else {}
    value = caps.get("isolation")
    return str(value) if value else None


def is_single_user_shared(server: Server) -> bool:
    """单用户隔离却是全平台共享（本机服务器除外：只有平台管理员能作为目标）"""
    return server.team_id is None and not server.is_local and server_isolation(server) == SINGLE_USER


def single_user_shared_servers_todo(db) -> Dict[str, Any]:
    """升级待办项：已是全平台共享、但 Agent 为单用户隔离的服务器（平台级，仅平台管理员可见）。

    返回与 services/governance.collect_todos 中 items 相同的结构，供其接入。"""
    rows = []
    for s in db.query(Server).filter(Server.team_id.is_(None)).order_by(Server.id).all():
        if not is_single_user_shared(s):
            continue
        rows.append({"id": s.id, "kind": "server", "name": s.name, "host": s.host, "team_id": None,
                     "team_name": None, "isolation": server_isolation(s),
                     "suggestion": "为服务器指定归属团队（单用户隔离不能多团队共用），或改用双用户 / Docker 隔离"})
    return {"key": "single_user_shared_servers", "title": "单用户隔离却全平台共享的服务器",
            "suggestion": "单用户模式下任务代码可读取 Agent 可读的文件（含节点令牌），只能用于团队自有服务器：请指定归属团队",
            "count": len(rows), "items": rows, "platform_only": True}


def revoke_tokens(server: Server) -> None:
    """吊销 Agent v1 的节点令牌与未用的注册令牌（disabled 时调用）。之后该 Agent 的请求一律 401，需要重新注册。"""
    server.token_hash = None
    server.prev_token_hash = None
    server.prev_token_expires_at = None
    server.enroll_token_hash = None
    server.enroll_expires_at = None
    server.enroll_agent_id = None
    server.boot_id = None
    server.heartbeat_seq = None
    if server.agent_state in ("online", "upgrading", "incompatible"):
        server.agent_state = "offline"


class ServerService:
    """服务器管理服务"""

    def __init__(self, db: Session):
        self.db = db

    # ============ 基础 CRUD ============

    def create_server(
        self,
        name: str,
        host: str,
        region: Optional[str] = None,
        labels: Optional[Dict] = None,
        description: Optional[str] = None,
        team_id: Optional[int] = None,
        slots_total: int = 0,
    ) -> Server:
        existing = self.db.query(Server).filter(Server.name == name).first()
        if existing:
            raise ValueError(f"服务器名称 '{name}' 已存在")
        if team_id is not None:
            self._check_team(team_id)

        server = Server(
            name=name,
            host=host,
            region=region,
            labels=validate_labels(labels) or {},
            description=description,
            status=ServerStatus.UNKNOWN,
            team_id=team_id,
            slots_total=max(0, int(slots_total or 0)),
        )
        self.db.add(server)
        self.db.commit()
        self.db.refresh(server)
        logger.info(f"创建服务器: {name} ({host})")
        return server

    def _check_team(self, team_id: int) -> Team:
        team = self.db.query(Team).filter(Team.id == team_id, Team.archived_at.is_(None)).first()
        if team is None:
            raise ValueError("团队不存在或已归档")
        return team

    def get_server(self, server_id: int) -> Optional[Server]:
        return self.db.query(Server).filter(Server.id == server_id).first()

    def get_servers(
        self,
        status: Optional[ServerStatus] = None,
        keyword: Optional[str] = None,
        skip: int = 0,
        limit: int = 20,
        team_ids: Optional[Iterable[int]] = None,
        admin_state: Optional[str] = None,
        agent_state: Optional[str] = None,
    ):
        """team_ids 为 None 表示不限（平台管理员）；否则只返回共享服务器与这些团队的服务器"""
        query = self.db.query(Server)
        if team_ids is not None:
            ids = list(team_ids)
            query = query.filter(or_(Server.team_id.is_(None), Server.team_id.in_(ids)) if ids
                                 else Server.team_id.is_(None))
        if status:
            query = query.filter(Server.status == status)
        if admin_state:
            query = query.filter(Server.admin_state == admin_state)
        if agent_state:
            query = query.filter(Server.agent_state == agent_state)
        if keyword:
            kw = f"%{keyword}%"
            query = query.filter(
                (Server.name.like(kw)) | (Server.host.like(kw))
            )
        total = query.count()
        servers = (
            query.order_by(Server.created_at.desc(), Server.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )
        return servers, total

    def update_server(
        self,
        server_id: int,
        name: Optional[str] = None,
        region: Optional[str] = None,
        labels: Optional[Dict] = None,
        description: Optional[str] = None,
        host: Optional[str] = None,
    ) -> Optional[Server]:
        server = self.get_server(server_id)
        if not server:
            return None
        if name is not None:
            existing = self.db.query(Server).filter(
                Server.name == name, Server.id != server_id
            ).first()
            if existing:
                raise ValueError(f"服务器名称 '{name}' 已存在")
            server.name = name
        if host is not None and host.strip():
            server.host = host.strip()
        if region is not None:
            server.region = region
        if labels is not None:
            server.labels = validate_labels(labels)
        if description is not None:
            server.description = description
        self.db.commit()
        self.db.refresh(server)
        return server

    def update_admin(self, server_id: int, fields: Dict[str, Any]) -> Optional[Server]:
        """管理员设置：admin_state / slots_total / labels / team_id（team_id 显式为 None = 改为全平台共享）。

        - disabled：吊销节点令牌（Agent 之后 401，需要重新生成注册令牌并注册）；
        - maintenance 同步旧 status=MAINTENANCE（旧执行器据此拒绝派发）；离开 maintenance 时恢复为按通道聚合。"""
        server = self.get_server(server_id)
        if not server:
            return None
        # 单用户隔离的服务器不能改为全平台共享（先校验，避免部分字段已改）
        if ("team_id" in fields and fields["team_id"] is None and server.team_id is not None
                and not server.is_local and server_isolation(server) == SINGLE_USER):
            raise ValueError(SINGLE_USER_SHARE_MESSAGE)
        if "admin_state" in fields and fields["admin_state"] is not None:
            state = fields["admin_state"]
            if state not in ADMIN_STATES:
                raise ValueError(f"admin_state 只能是 {' / '.join(ADMIN_STATES)}")
            prev = server.admin_state or "active"
            server.admin_state = state
            if state == "disabled" and prev != "disabled":
                revoke_tokens(server)
            if state == "maintenance":
                server.status = ServerStatus.MAINTENANCE
            elif server.status == ServerStatus.MAINTENANCE:
                server.status = ServerStatus.UNKNOWN
        if "slots_total" in fields and fields["slots_total"] is not None:
            slots = int(fields["slots_total"])
            if slots < 0 or slots > 1024:
                raise ValueError("slots_total 范围 0–1024（0 = 以 Agent 上报为准）")
            server.slots_total = slots
        if "labels" in fields and fields["labels"] is not None:
            server.labels = validate_labels(fields["labels"])
        if "team_id" in fields:
            team_id = fields["team_id"]
            if team_id is not None:
                self._check_team(int(team_id))
            server.team_id = team_id
        self.db.commit()
        if server.status != ServerStatus.MAINTENANCE:
            self.aggregate_server_status(server)
        self.db.refresh(server)
        return server

    # ============ 删除（N6） ============

    def _node_ids(self, server_id: int) -> List[int]:
        return [n for (n,) in self.db.query(Node.id).filter(Node.server_id == server_id).all()]

    def active_run_count(self, server_id: Optional[int] = None, node_ids: Optional[List[int]] = None) -> int:
        conds = []
        if server_id is not None:
            conds.append(TaskInstance.server_id == server_id)
        if node_ids:
            conds.append(TaskInstance.node_id.in_(node_ids))
        if not conds:
            return 0
        return self.db.query(func.count(TaskInstance.id)).filter(
            TaskInstance.status.in_(ACTIVE_RUN_STATUSES), or_(*conds)).scalar() or 0

    def _schedules_referencing(self, server_id: Optional[int], node_ids: List[int]) -> List[Schedule]:
        conds = []
        if server_id is not None:
            conds.append(Schedule.server_id == server_id)
        if node_ids:
            conds.append(Schedule.node_id.in_(node_ids))
        rows = self.db.query(Schedule).filter(or_(*conds)).all() if conds else []
        if server_id is not None:
            # target 指定了该服务器但 server_id 列没写（直接改库等）的也算
            seen = {s.id for s in rows}
            for s in self.db.query(Schedule).filter(Schedule.target.isnot(None)).all():
                t = s.target if isinstance(s.target, dict) else {}
                if s.id not in seen and t.get("server_id") == server_id:
                    rows.append(s)
        return rows

    def detach_history(self, server_name: str, server_id: Optional[int] = None,
                       node_ids: Optional[List[int]] = None) -> None:
        """历史运行与软删除调度的外键置空，运行保留服务器名称快照"""
        if server_id is not None:
            self.db.query(TaskInstance).filter(TaskInstance.server_id == server_id).update(
                {TaskInstance.server_name: func.coalesce(TaskInstance.server_name, server_name),
                 TaskInstance.server_id: None}, synchronize_session=False)
        if node_ids:
            self.db.query(TaskInstance).filter(TaskInstance.node_id.in_(node_ids)).update(
                {TaskInstance.server_name: func.coalesce(TaskInstance.server_name, server_name),
                 TaskInstance.node_id: None}, synchronize_session=False)
            self.db.query(Deploy).filter(Deploy.node_id.in_(node_ids)).update(
                {Deploy.node_id: None}, synchronize_session=False)
            self.db.query(Container).filter(Container.node_id.in_(node_ids)).delete(synchronize_session=False)

    def delete_server(self, server_id: int) -> bool:
        """删除服务器（连同其旧通道、管理通道、作业）。

        约束：服务器及其旧通道上没有活跃运行（排队 / 准备 / 运行 / 暂停 / 停止中）；没有未删除的调度指向它。
        历史运行的 server_id / node_id 置空，server_name 保留快照。"""
        server = self.get_server(server_id)
        if not server:
            return False
        node_ids = self._node_ids(server_id)
        active = self.active_run_count(server_id, node_ids)
        if active:
            raise ValueError(f"服务器上还有 {active} 个活跃运行（排队 / 运行中），请先停止或等待结束")
        schedules = self._schedules_referencing(server_id, node_ids)
        live = [s for s in schedules if s.deleted_at is None]
        if live:
            names = "、".join((s.name or f"#{s.id}") for s in live[:5])
            raise ValueError(f"还有 {len(live)} 个调度指向该服务器（{names}），请先修改或删除这些调度")
        for s in schedules:  # 软删除的调度：断开引用
            s.node_id = None
            s.server_id = None
            if isinstance(s.target, dict) and s.target.get("server_id") == server_id:
                s.target = None
        self.detach_history(server.name, server_id, node_ids)
        if node_ids:
            self.db.query(Node).filter(Node.id.in_(node_ids)).delete(synchronize_session=False)
        self.db.query(ServerAccess).filter(ServerAccess.server_id == server_id).delete(synchronize_session=False)
        self.db.query(ServerJob).filter(ServerJob.server_id == server_id).delete(synchronize_session=False)
        name = server.name
        self.db.delete(server)
        self.db.commit()
        logger.info(f"删除服务器: {name}")
        return True

    # ============ 探测与状态聚合 ============

    def _tcp_ping(self, host: str, port: int) -> bool:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5)
            try:
                return sock.connect_ex((host, port)) == 0
            finally:
                sock.close()
        except Exception:
            return False

    @staticmethod
    def _docker_endpoint(node: Node, default_host: str):
        """旧 Docker 通道的 (host, port)：docker_host 为 tcp:// 地址时取其主机与端口，否则用节点 host / port；
        unix socket（本机）返回 None（无法从控制面探测）"""
        from urllib.parse import urlparse
        dh = (node.docker_host or "").strip()
        if dh:
            if not dh.startswith(("tcp://", "http://", "https://")):
                return None
            u = urlparse(dh)
            return (u.hostname or node.host or default_host, u.port or (int(node.port) if node.port else 2375))
        return (node.host or default_host, int(node.port) if node.port else 2375)

    def legacy_probe_targets(self, server: Server, nodes: List[Node]) -> Dict[str, Optional[tuple]]:
        """旧通道探测目标（附录 N5 / N18：不再写死 22 / 2375，使用节点 / 管理通道配置的端口）。

        - ssh：第一个 SSH 通道的 (ssh_host, ssh_port)；没有 SSH 通道时用管理通道（server_access）的主机与端口；
        - docker：第一个 Docker 通道的 docker_host / host:port；
        没有对应通道 → None（不探测）。"""
        ssh = docker = None
        for n in nodes:
            if ssh is None and n.connect_type == "ssh":
                ssh = (n.ssh_host or n.host or server.host, int(n.ssh_port or n.port or 22))
            if docker is None and n.connect_type == "docker":
                docker = self._docker_endpoint(n, server.host)
        if ssh is None:
            access = self.get_access(server.id)
            if access is not None:
                ssh = (access.host or server.host, int(access.port or 22))
        return {"ssh": ssh, "docker": docker}

    def _probe_docker_system_info(self, host: str, port: int = 2375) -> Dict[str, Any]:
        """通过开放的 Docker API 采集宿主机系统信息（无需凭据）"""
        import json as _json
        import urllib.request

        try:
            with urllib.request.urlopen(f"http://{host}:{port}/info", timeout=5) as r:
                info = _json.loads(r.read() or b"{}")
            return {
                "os_type": info.get("OSType"),
                "os_version": info.get("OperatingSystem"),
                "cpu_cores": info.get("NCPU"),
                "memory_total": info.get("MemTotal"),
            }
        except Exception as e:
            logger.warning(f"Docker API 系统信息采集失败 {host}:{port}: {e}")
            return {}

    def probe_server(self, server_id: int) -> Dict[str, Any]:
        """
        探测服务器。

        - 已注册 Agent v1 的服务器：不做 TCP 探活（心跳即健康），只按 agent_state 聚合状态；
        - 其余（只有旧通道）：旧执行器开启时，按通道配置的端口探测可达性 + 逐通道握手采集系统信息 + 聚合状态；
          旧执行器关闭（LEGACY_EXECUTORS=false）时不连接任何旧通道，只聚合状态并提示安装 Agent v1。
        """
        from app.core.config import settings
        server = self.get_server(server_id)
        if not server:
            raise ValueError("服务器不存在")

        if is_v1_server(server):
            self.aggregate_server_status(server)
            return {
                "server_id": server.id,
                "ports": None,
                "agent_state": server.agent_state,
                "last_heartbeat_at": server.last_heartbeat_at.isoformat() if server.last_heartbeat_at else None,
                "status": server.status.value if hasattr(server.status, "value") else server.status,
                "os_type": server.os_type,
                "os_version": server.os_version,
                "cpu_cores": server.cpu_cores,
                "memory_total": server.memory_total,
                "last_probed_at": server.last_probed_at.isoformat() if server.last_probed_at else None,
                "message": "已注册 Agent v1：以心跳为准，不做端口探测",
            }

        if not settings.LEGACY_EXECUTORS:
            self.aggregate_server_status(server)
            return {
                "server_id": server.id,
                "ports": None,
                "legacy_disabled": True,
                "status": server.status.value if hasattr(server.status, "value") else server.status,
                "os_type": server.os_type,
                "os_version": server.os_version,
                "cpu_cores": server.cpu_cores,
                "memory_total": server.memory_total,
                "last_probed_at": server.last_probed_at.isoformat() if server.last_probed_at else None,
                "message": "旧执行器已关闭（LEGACY_EXECUTORS=false）：不探测旧通道；请为该服务器安装 Agent v1",
            }

        nodes = self.db.query(Node).filter(Node.server_id == server_id).all()
        targets = self.legacy_probe_targets(server, nodes)
        ports: Dict[str, Any] = {}
        for kind, target in targets.items():
            ports[kind] = self._tcp_ping(*target) if target else None
            ports[f"{kind}_port"] = target[1] if target else None

        # 逐通道真实握手（复用节点测试逻辑）
        from app.services.node_service import NodeService
        node_service = NodeService(self.db)

        # 按可信度排序采集系统信息：ssh > docker > agent
        _PRIORITY = {"ssh": 0, "docker": 1, "agent": 2}
        sorted_nodes = sorted(nodes, key=lambda n: _PRIORITY.get(n.connect_type, 3))
        filled = set()
        for node in sorted_nodes:
            try:
                result = node_service.test_connection(node.id)
                if result.get("status") != "connected":
                    continue
                for field in ("os_type", "os_version", "cpu_cores", "memory_total"):
                    if field not in filled and getattr(node, field):
                        setattr(server, field, getattr(node, field))
                        filled.add(field)
            except Exception as e:
                logger.warning(f"通道 {node.name} 握手失败: {e}")

        if len(filled) < 4 and ports.get("docker"):
            try:
                info = self._probe_docker_system_info(*targets["docker"])
                for field, val in info.items():
                    if field not in filled and val:
                        setattr(server, field, val)
                        filled.add(field)
            except Exception as e:
                logger.warning(f"Docker 系统信息探测失败: {e}")

        server.last_probed_at = cn_now()
        self.db.commit()
        self.aggregate_server_status(server)
        return {
            "server_id": server.id,
            "ports": ports,
            "status": server.status.value,
            "os_type": server.os_type,
            "os_version": server.os_version,
            "cpu_cores": server.cpu_cores,
            "memory_total": server.memory_total,
            "last_probed_at": server.last_probed_at.isoformat() if server.last_probed_at else None,
        }

    def aggregate_server_status(self, server: Optional[Server] = None):
        """聚合旧的 server.status（兼容展示与旧执行器的维护判断）：

        - MAINTENANCE 保持不变（人设）；
        - Agent v1 在线或任一旧通道在线 → online；都没有 → unknown；否则 offline。
        只写 status，从不写 admin_state（N3）。"""
        servers = [server] if server else self.db.query(Server).all()
        for s in servers:
            if s.status == ServerStatus.MAINTENANCE:
                continue
            nodes = self.db.query(Node).filter(Node.server_id == s.id).all()
            v1 = is_v1_server(s)
            if (v1 and s.agent_state == "online") or any(n.status == NodeStatus.ONLINE for n in nodes):
                s.status = ServerStatus.ONLINE
            elif not nodes and not v1:
                s.status = ServerStatus.UNKNOWN
            else:
                s.status = ServerStatus.OFFLINE
        self.db.commit()

    def aggregate_all_servers(self):
        """聚合所有服务器状态（后台健康检查调用）"""
        self.aggregate_server_status()

    # ============ 维护（兼容旧接口：等价于 admin_state=maintenance / active） ============

    def enter_maintenance(self, server_id: int) -> bool:
        """进入维护：admin_state=maintenance（Agent v1 停止领取），旧通道置维护（健康检查不再改回在线）"""
        server = self.get_server(server_id)
        if not server:
            return False

        from app.services.node_service import NodeService
        node_service = NodeService(self.db)
        for node in self.db.query(Node).filter(Node.server_id == server_id,
                                               Node.status == NodeStatus.ONLINE).all():
            try:
                node_service.drain_node(node.id, aggregate=False)
            except Exception as e:
                logger.warning(f"排空通道 {node.name} 失败: {e}")

        server.status = ServerStatus.MAINTENANCE
        server.admin_state = "maintenance"
        self.db.commit()
        return True

    def exit_maintenance(self, server_id: int) -> bool:
        """退出维护：admin_state=active，重新探测维护 / 排空中的旧通道，再聚合服务器状态"""
        server = self.get_server(server_id)
        if not server:
            return False

        from app.services.node_service import NodeService
        node_service = NodeService(self.db)
        nodes = self.db.query(Node).filter(Node.server_id == server_id).all()
        for node in nodes:
            if node.status in (NodeStatus.MAINTENANCE, NodeStatus.DRAINING):
                try:
                    node_service.test_connection(node.id)
                except Exception as e:
                    logger.warning(f"退出维护时重新探测通道 {node.name} 失败: {e}")

        server.status = ServerStatus.UNKNOWN
        if server.admin_state == "maintenance":
            server.admin_state = "active"
        self.db.commit()
        self.aggregate_server_status(server)
        return True

    # ============ 通道（旧）与序列化 ============

    def get_channel_summary(self, server_id: int) -> Dict[str, int]:
        nodes = self.db.query(Node).filter(Node.server_id == server_id).all()
        summary = {"ssh": 0, "docker": 0, "agent": 0}
        for n in nodes:
            if n.connect_type in summary:
                summary[n.connect_type] += 1
        return summary

    def get_server_nodes(self, server_id: int) -> List[Node]:
        return self.db.query(Node).filter(Node.server_id == server_id).all()

    def _run_counts(self, server_ids: List[int]) -> Dict[int, Dict[str, int]]:
        """每台服务器：在途（已领取 / 运行中）与指定给它、尚未领取的排队数"""
        out = {sid: {"inflight": 0, "queued": 0} for sid in server_ids}
        if not server_ids:
            return out
        held = (self.db.query(TaskInstance.server_id, func.count(TaskInstance.id))
                .filter(TaskInstance.server_id.in_(server_ids),
                        or_(TaskInstance.status.in_([TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.STOPPING]),
                            (TaskInstance.status == TaskStatus.PENDING) & TaskInstance.claimed_at.isnot(None)))
                .group_by(TaskInstance.server_id).all())
        for sid, n in held:
            out[sid]["inflight"] = n
        queued = (self.db.query(TaskInstance.server_id, func.count(TaskInstance.id))
                  .filter(TaskInstance.server_id.in_(server_ids), TaskInstance.status == TaskStatus.PENDING,
                          TaskInstance.claimed_at.is_(None))
                  .group_by(TaskInstance.server_id).all())
        for sid, n in queued:
            out[sid]["queued"] = n
        return out

    def serialize_many(self, servers: List[Server]) -> List[Dict[str, Any]]:
        ids = [s.id for s in servers]
        counts = self._run_counts(ids)
        nodes: Dict[int, List[Node]] = {sid: [] for sid in ids}
        if ids:
            for n in self.db.query(Node).filter(Node.server_id.in_(ids)).all():
                nodes[n.server_id].append(n)
        access = {sid for (sid,) in self.db.query(ServerAccess.server_id).filter(ServerAccess.server_id.in_(ids)).all()} if ids else set()
        teams = {}
        team_ids = {s.team_id for s in servers if s.team_id}
        if team_ids:
            teams = {t.id: t.name for t in self.db.query(Team).filter(Team.id.in_(team_ids)).all()}
        return [self._serialize(s, nodes.get(s.id, []), counts.get(s.id), s.id in access, teams.get(s.team_id))
                for s in servers]

    def serialize_server(self, server: Server) -> Dict[str, Any]:
        return self.serialize_many([server])[0]

    def _serialize(self, server: Server, nodes: List[Node], counts: Optional[Dict[str, int]],
                   has_access: bool, team_name: Optional[str]) -> Dict[str, Any]:
        from app.services.agent_v1 import server_capacity
        online_channels = sum(1 for n in nodes if n.status == NodeStatus.ONLINE)
        summary = {"ssh": 0, "docker": 0, "agent": 0}
        for n in nodes:
            if n.connect_type in summary:
                summary[n.connect_type] += 1
        caps = server.capabilities if isinstance(server.capabilities, dict) else {}
        legacy_agents = [
            {"id": n.id, "name": n.name, "status": n.status.value if hasattr(n.status, "value") else n.status,
             "agent_version": n.agent_version,
             "last_heartbeat": n.last_heartbeat.isoformat() if n.last_heartbeat else None}
            for n in nodes if n.connect_type == "agent"
        ]
        v1 = is_v1_server(server)
        needs_upgrade = (bool(legacy_agents) or server.agent_state == "incompatible"
                         or (not v1 and (summary["ssh"] or summary["docker"] or caps.get("legacy_docker"))))
        counts = counts or {"inflight": 0, "queued": 0}
        return {
            "id": server.id,
            "name": server.name,
            "host": server.host,
            "os_type": server.os_type,
            "os_version": server.os_version,
            "cpu_cores": server.cpu_cores,
            "memory_total": server.memory_total,
            "disk_total": server.disk_total,
            "region": server.region,
            "labels": server.labels,
            "description": server.description,
            "status": server.status.value if hasattr(server.status, "value") else server.status,
            "last_probed_at": server.last_probed_at,
            "channel_summary": summary,
            "team_id": server.team_id,
            "team_name": team_name,
            "is_local": bool(server.is_local),
            # 任务隔离方式（Agent 上报）：single_user = 任务与 Agent 同权限；None = 未注册 / 未上报
            "isolation": server_isolation(server),
            "isolation_shared_conflict": is_single_user_shared(server),
            "admin_state": server.admin_state,
            "agent_state": server.agent_state,
            "agent": {
                "state": server.agent_state,
                "agent_id": server.agent_id,
                "version": server.agent_version,
                "protocol_version": server.protocol_version,
                "last_heartbeat_at": server.last_heartbeat_at,
                "slots_total": server.slots_total,
                "slots_reported": server.slots_reported,
                "capacity": server_capacity(server),
                "capabilities": server.capabilities,
                "resources": server.resources,
                "enrolled": bool(server.token_hash),
                "enroll_pending": bool(server.enroll_token_hash),
                "enroll_expires_at": server.enroll_expires_at,
            },
            "slots_total": server.slots_total,
            "runs_inflight": counts["inflight"],
            "runs_queued": counts["queued"],
            "has_access": has_access,
            "legacy": {
                "agent_nodes": legacy_agents,
                "ssh_channels": summary["ssh"],
                "docker_channels": summary["docker"],
                "docker_flag": bool(caps.get("legacy_docker")),
                "needs_upgrade": bool(needs_upgrade),
            },
            "online_channels": online_channels,
            "created_at": server.created_at,
            "updated_at": server.updated_at,
        }

    # ============ 管理通道（server_access） ============

    def get_access(self, server_id: int) -> Optional[ServerAccess]:
        return self.db.query(ServerAccess).filter(ServerAccess.server_id == server_id).first()

    @staticmethod
    def serialize_access(access: Optional[ServerAccess], server: Server) -> Dict[str, Any]:
        """不回显密文：只给出是否已设置"""
        if access is None:
            return {"configured": False, "server_id": server.id, "host": None, "effective_host": server.host,
                    "port": 22, "user": None, "auth_type": None, "has_secret": False, "host_key_fingerprint": None}
        return {
            "configured": True,
            "server_id": server.id,
            "host": access.host,
            "effective_host": access.host or server.host,
            "port": access.port,
            "user": access.user,
            "auth_type": access.auth_type,
            "has_secret": bool(access.secret_enc),
            "host_key_fingerprint": access.host_key_fingerprint,
            "updated_at": access.updated_at,
        }

    def upsert_access(self, server: Server, data: Dict[str, Any]) -> ServerAccess:
        """新建或修改管理通道。secret 不传 = 保持原值；传空串 = 清除。主机或端口变化时清空记录的主机指纹。"""
        from app.core.crypto import encrypt_if_plain
        access = self.get_access(server.id)
        if access is None:
            access = ServerAccess(server_id=server.id, created_at=cn_now())
            self.db.add(access)
        auth_type = data.get("auth_type") or access.auth_type or "key"
        if auth_type not in ("password", "key"):
            raise ValueError("auth_type 只能是 password 或 key")
        port = data.get("port") if data.get("port") is not None else (access.port or 22)
        if not (1 <= int(port) <= 65535):
            raise ValueError("端口范围 1–65535")
        host = data.get("host", access.host)
        host = (host or "").strip() or None
        if host != access.host or int(port) != (access.port or 22):
            access.host_key_fingerprint = None
        access.host = host
        access.port = int(port)
        if "user" in data:
            access.user = (data.get("user") or "").strip() or None
        if auth_type != access.auth_type and "secret" not in data:
            access.secret_enc = None  # 认证方式变了，旧密文不再适用
        access.auth_type = auth_type
        if "secret" in data:
            secret = data.get("secret")
            access.secret_enc = encrypt_if_plain(secret) if secret else None
        if data.get("reset_fingerprint"):
            access.host_key_fingerprint = None
        access.updated_at = cn_now()
        self.db.commit()
        self.db.refresh(access)
        return access

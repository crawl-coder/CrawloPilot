"""
Agent 节点控制端 API

节点上的 agent 程序通过这些接口与控制端通信：
- register  注册（携带 token）→ 获得 node_id
- heartbeat 心跳（资源/进程状态）
- tasks     领取待执行任务
- code      下载爬虫代码包
- report    回报任务终态/指标
- logs      实时上报日志
- status    查询任务状态（含停止标记）

认证方式：node_id + token（agent 专用，不依赖用户 JWT）；库里只存令牌的 SHA-256（node.agent_token_hash，
与 Agent v1 同算法），鉴权比对哈希。

弃用：旧执行器关闭（LEGACY_EXECUTORS=false，3.0 默认）时本路由全部返回 410 Gone，提示为服务器安装 Agent v1。
3.1 删除。
"""

import hmac
import logging
from pathlib import Path
from app.core.config import settings
from app.core.time_utils import cn_now
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.audit import no_audit
from app.core.database import get_db
from app.models import Node, NodeStatus, TaskInstance, TaskStatus, DeployMode
from app.services import run_state
from app.services.node_service import hash_agent_token
from app.core.permissions import requires, AGENT_TOKEN

logger = logging.getLogger(__name__)

LEGACY_AGENT_GONE_MESSAGE = (
    "旧 Agent 协议已停用（LEGACY_EXECUTORS=false）：请为该服务器安装 Agent v1"
    "（服务器详情 → 安装 Agent，或一行安装命令），或设 LEGACY_EXECUTORS=true（3.1 移除）"
)


def legacy_agent_gate() -> None:
    """旧执行器关闭时旧 Agent 协议整体 410（路由级依赖，先于鉴权与业务逻辑）"""
    from app.services.run_service import legacy_executors_enabled
    if not legacy_executors_enabled():
        raise HTTPException(status_code=410, detail=LEGACY_AGENT_GONE_MESSAGE)


router = APIRouter(prefix="/nodes/agent", tags=["Agent节点（旧协议，弃用）"],
                   dependencies=[Depends(legacy_agent_gate)])

# 任务日志目录（与本地/SSH/Docker 执行器共用：项目根 uploads/_task_logs）
LOGS_DIR = Path(settings.UPLOAD_DIR) / "_task_logs"


# ==================== Schemas ====================

class AgentRegister(BaseModel):
    token: str
    hostname: Optional[str] = None
    os_type: Optional[str] = None
    os_version: Optional[str] = None
    cpu_cores: Optional[int] = None
    memory_total: Optional[int] = None
    agent_version: Optional[str] = None
    protocol_version: Optional[int] = None  # A7：协议版本号（递增整数）
    public_ip: Optional[str] = None
    private_ip: Optional[str] = None


class AgentHeartbeat(BaseModel):
    node_id: int
    token: str
    cpu_usage: Optional[float] = None
    memory_usage: Optional[float] = None
    disk_usage: Optional[float] = None
    container_count: Optional[int] = None


class AgentTaskReport(BaseModel):
    node_id: int
    status: str
    pages_crawled: Optional[int] = 0
    items_scraped: Optional[int] = 0
    errors_count: Optional[int] = 0
    error_message: Optional[str] = None
    logs: Optional[str] = None


class AgentLogs(BaseModel):
    node_id: int
    logs: str


# ==================== 工具 ====================

def _token_matches(node: Optional[Node], given: Optional[str]) -> bool:
    """令牌是否匹配节点：比对 SHA-256（常量时间）；任一方为空都视为不匹配"""
    if node is None or not node.agent_token_hash or not given:
        return False
    return hmac.compare_digest(node.agent_token_hash.encode("ascii"), hash_agent_token(given).encode("ascii"))


def _get_node_by_token(db: Session, token: str) -> Optional[Node]:
    """按令牌找 Agent 节点：按哈希等值查询（库里只有哈希，查询耗时不泄露明文）"""
    if not token:
        return None
    node = db.query(Node).filter(Node.connect_type == "agent",
                                 Node.agent_token_hash == hash_agent_token(token)).first()
    return node if _token_matches(node, token) else None


def _extract_token(request: Request) -> Optional[str]:
    """仅从 Authorization: Bearer header 取 token。

    不再接受 body/query 中的 token（避免 token-in-URL 泄露）。
    旧版 agent 已全部升级为 Bearer，无兼容负担。
    """
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return None


def _validate_agent(db: Session, node_id: int, token: str) -> Node:
    node = db.query(Node).filter(Node.id == node_id).first()
    if not node or node.connect_type != "agent" or not _token_matches(node, token):
        raise HTTPException(status_code=401, detail="Agent 认证失败")
    return node


def _get_node_task(db: Session, node: Node, task_id: int) -> TaskInstance:
    """任务级接口的归属校验（S6）：任务必须分配给当前 Agent 节点。
    不属于本节点与不存在一样返回 404，不泄露其他节点的任务。"""
    task = db.query(TaskInstance).filter(
        TaskInstance.id == task_id,
        TaskInstance.node_id == node.id,
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


def _task_log_path(task_id) -> Path:
    return LOGS_DIR / f"task_{task_id}.log"


def _task_revision(db: Session, task: TaskInstance):
    """任务钉住的代码版本（N14：摘要是代码包内容的 sha256，领取与下载用的是同一个包）。

    P1 之前创建、还没有 revision_id 的排队任务：领取时把当前代码目录打包并钉住。
    """
    from app.services import code_revision as revisions
    rev = revisions.get_revision(db, task.revision_id)
    if rev is None and task.spider:
        try:
            rev = revisions.snapshot_spider(db, task.spider)
            task.revision_id = rev.id
            db.commit()
        except Exception as e:
            logger.warning(f"任务 {task.id} 打包代码版本失败: {e}")
            db.rollback()
            return None
    return rev


def _write_task_logs(task_id, logs: str):
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        _task_log_path(task_id).write_text(logs or "", encoding="utf-8")
    except Exception as e:
        logger.warning(f"写 Agent 任务日志失败: {e}")


def _append_task_logs(task_id, logs: str):
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with open(_task_log_path(task_id), "a", encoding="utf-8") as f:
            f.write(logs or "")
    except Exception as e:
        logger.warning(f"追加 Agent 任务日志失败: {e}")


# ==================== API ====================

@router.post("/register")
@no_audit("Agent 内部通信（令牌认证，高频；任务状态变化记在任务记录里）")
@requires(AGENT_TOKEN)
async def agent_register(
    data: AgentRegister,
    request: Request,
    db: Session = Depends(get_db),
):
    """Agent 注册：用令牌换取 node_id（Bearer header）"""
    token = _extract_token(request)
    node = _get_node_by_token(db, token or "")
    if not node:
        raise HTTPException(status_code=401, detail="无效的 Agent 令牌")

    node.agent_status = "online"
    node.status = NodeStatus.ONLINE
    node.last_heartbeat = cn_now()
    node.agent_version = data.agent_version or node.agent_version
    node.protocol_version = data.protocol_version if data.protocol_version is not None else node.protocol_version
    if data.hostname:
        # 节点名以创建时用户指定为准；hostname 仅记录到 labels，
        # 避免多个 agent 同主机名时撞 node.name 唯一索引（500 IntegrityError）
        labels = dict(node.labels or {})
        labels["hostname"] = data.hostname
        node.labels = labels
    if data.os_type:
        node.os_type = data.os_type
    if data.os_version:
        node.os_version = data.os_version
    if data.cpu_cores:
        node.cpu_cores = data.cpu_cores
    if data.memory_total:
        node.memory_total = data.memory_total
    if data.public_ip:
        node.public_ip = data.public_ip
    if data.private_ip:
        node.private_ip = data.private_ip
    db.commit()
    db.refresh(node)

    logger.info(f"Agent 注册成功: node={node.id} ({node.name})")
    return {
        "node_id": node.id,
        "name": node.name,
        "task_poll_interval": 5,
    }


@router.post("/heartbeat")
@no_audit("Agent 内部通信（令牌认证，高频；任务状态变化记在任务记录里）")
@requires(AGENT_TOKEN)
async def agent_heartbeat(
    data: AgentHeartbeat,
    request: Request,
    db: Session = Depends(get_db),
):
    """Agent 心跳（Bearer header）"""
    token = _extract_token(request)
    node = _validate_agent(db, data.node_id, token or "")
    node.last_heartbeat = cn_now()
    node.agent_status = "online"
    # N3：维护 / 排空是人设状态，心跳不覆盖
    if node.status not in (NodeStatus.MAINTENANCE, NodeStatus.DRAINING):
        node.status = NodeStatus.ONLINE
    if data.cpu_usage is not None:
        node.cpu_usage = data.cpu_usage
    if data.memory_usage is not None:
        node.memory_usage = data.memory_usage
    if data.disk_usage is not None:
        node.disk_usage = data.disk_usage
    if data.container_count is not None:
        node.container_count = data.container_count
    db.commit()
    return {"ok": True, "node_id": node.id}


@router.get("/tasks")
@requires(AGENT_TOKEN)
async def agent_get_tasks(
    node_id: int,
    request: Request,
    long_poll: int = 0,
    db: Session = Depends(get_db),
):
    """领取待执行任务（同一时间只给一个）

    long_poll=1 时长轮询：无任务时挂起最多 25 秒，减少节点空载轮询压力；
    有任务立即返回。鉴权走 Authorization: Bearer header。
    """
    import asyncio
    import time as _time
    token = _extract_token(request)
    node = _validate_agent(db, node_id, token or "")
    wait_seconds = min(max(long_poll, 0), 25)
    deadline = _time.time() + wait_seconds

    while True:
        task = (
            db.query(TaskInstance)
            .filter(
                TaskInstance.deploy_mode == DeployMode.AGENT,
                TaskInstance.node_id == node.id,
                TaskInstance.status == TaskStatus.PENDING,
            )
            .order_by(TaskInstance.id.asc())
            .first()
        )
        if task:
            # 原子领取（经 run_state.transition 条件 UPDATE）：只有一个 agent 能把 PENDING 改成 RUNNING，
            # 避免多个 agent 同时读到同一 PENDING 任务导致重复执行。
            # Agent 协议 v1 之前没有 PREPARING：领取即 RUNNING，准备阶段的进度靠 /status、/logs 心跳。
            now = cn_now()
            if not run_state.transition(db, task.id, {TaskStatus.PENDING}, TaskStatus.RUNNING,
                                        claimed_at=now, last_heartbeat_at=now):
                # 已被其他 agent 抢占 / 已取消，继续找下一个
                continue
            db.refresh(task)
            rev = _task_revision(db, task)
            from app.services.task_service import agent_task_env
            return {
                "task": {
                    "task_id": task.id,
                    "spider_id": task.spider_id,
                    "spider_name": task.spider_name,
                    "entry_file": task.spider.entry_file if task.spider else None,
                    "args": task.legacy_args,
                    "env": agent_task_env(task),
                    "timeout_seconds": task.timeout_seconds or None,
                    # 真实内容摘要（N14）：Agent 按它缓存代码，不变则免下载
                    "code_digest": rev.digest if rev else "",
                    "revision_id": rev.id if rev else None,
                }
            }

        if not wait_seconds or _time.time() >= deadline:
            return {"task": None}
        await asyncio.sleep(2)


@router.get("/tasks/{task_id}/status")
@requires(AGENT_TOKEN)
async def agent_get_task_status(
    task_id: int,
    node_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """查询任务状态（Agent 运行中轮询，检测停止标记）"""
    token = _extract_token(request)
    node = _validate_agent(db, node_id, token or "")
    task = _get_node_task(db, node, task_id)
    # Agent 运行期间每 1.5 秒轮询一次：顺带作为任务心跳（Agent 协议 v1 之前的过渡做法）
    run_state.heartbeat(task.id, db=db)
    db.refresh(task)
    # 停止意图：desired_state=stop（取代 stats.stop_requested）；Agent 端协议不变
    stop_requested = task.desired_state == "stop" or task.status == TaskStatus.STOPPING
    return {
        "status": task.status.value if hasattr(task.status, "value") else task.status,
        "stop_requested": bool(stop_requested),
        "desired_state": task.desired_state,
    }


@router.get("/tasks/{task_id}/code")
@requires(AGENT_TOKEN)
async def agent_get_task_code(
    task_id: int,
    node_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """下载任务钉住的代码版本（tar.gz，顶层目录 code/）。

    V3 P1：返回 revision 对应的代码包文件本身，不再现场打包可变的代码目录——
    派发后修改代码不影响已派发的任务；X-Code-Digest 为代码包内容摘要（与领取时的 code_digest 一致）。
    """
    from app.services import code_revision as revisions

    token = _extract_token(request)
    node = _validate_agent(db, node_id, token or "")
    task = _get_node_task(db, node, task_id)
    if not task.spider_id and not task.revision_id:
        raise HTTPException(status_code=404, detail="任务或爬虫不存在")
    rev = _task_revision(db, task)
    if rev is None:
        raise HTTPException(status_code=400, detail="爬虫代码目录不存在")
    try:
        path = revisions.ensure_available(rev)
    except revisions.RevisionUnavailable as e:
        raise HTTPException(status_code=410, detail=str(e))
    run_state.heartbeat(task.id, db=db)
    return FileResponse(
        str(path),
        media_type="application/gzip",
        filename=f"task_{task_id}.tar.gz",
        headers={"X-Code-Digest": rev.digest},
    )


@router.post("/tasks/{task_id}/logs")
@no_audit("Agent 内部通信（令牌认证，高频；任务状态变化记在任务记录里）")
@requires(AGENT_TOKEN)
async def agent_upload_logs(
    task_id: int,
    data: AgentLogs,
    request: Request,
    db: Session = Depends(get_db),
):
    """实时上报日志（追加写入，Bearer header）"""
    token = _extract_token(request)
    node = _validate_agent(db, data.node_id, token or "")
    _get_node_task(db, node, task_id)
    _append_task_logs(task_id, data.logs)
    run_state.heartbeat(task_id, db=db)  # 日志上报也是心跳
    return {"ok": True}


@router.post("/tasks/{task_id}/report")
@no_audit("Agent 内部通信（令牌认证，高频；任务状态变化记在任务记录里）")
@requires(AGENT_TOKEN)
async def agent_report_task(
    task_id: int,
    data: AgentTaskReport,
    request: Request,
    db: Session = Depends(get_db),
):
    """回报任务终态（Bearer header）"""
    token = _extract_token(request)
    node = _validate_agent(db, data.node_id, token or "")
    task = _get_node_task(db, node, task_id)

    try:
        status = TaskStatus(data.status)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"无效的任务状态: {data.status}")

    if status not in run_state.TERMINAL_STATUSES or status == TaskStatus.LOST:
        raise HTTPException(status_code=400, detail=f"Agent 只能回报终态: {data.status}")

    # 终态原子更新（经 run_state：终态不可覆盖；STOPPING 下记为 CANCELLED；爬虫 / 调度统计统一回写）
    updated = run_state.complete_run(
        task_id, status, cn_now(),
        data.pages_crawled or 0, data.items_scraped or 0, data.errors_count or 0,
        data.error_message, deploy_mode=DeployMode.AGENT,
        logs=data.logs, log_dir=LOGS_DIR,
    )

    if not updated:
        logger.info(f"Agent 回报任务 {task_id} 终态 {status.value}，但任务已是终态，已忽略")

    db.expire_all()
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    logger.info(
        f"Agent 任务 {task_id} 完成: {status.value}, "
        f"pages={task.pages_crawled}, items={task.items_scraped}, duration={task.duration}s"
    )
    return {"ok": True}

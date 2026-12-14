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

认证方式：node_id + token（agent 专用，不依赖用户 JWT）
"""

import hmac
import io
import os
import tarfile
import logging
from pathlib import Path
from app.core.config import settings
from datetime import datetime
from app.core.time_utils import cn_now
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.database import get_db, SessionLocal
from app.models import Node, NodeStatus, TaskInstance, TaskStatus, Spider, DeployMode
from app.services.code_dir import existing_spider_code_dir

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/nodes/agent", tags=["Agent节点"])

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

def _token_equal(expected: Optional[str], given: Optional[str]) -> bool:
    """常量时间比较令牌；任一方为空都视为不匹配"""
    if not expected or not given:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), given.encode("utf-8"))


def _get_node_by_token(db: Session, token: str) -> Optional[Node]:
    """按令牌找 Agent 节点：逐个常量时间比较，不用 SQL 等值查询（避免基于耗时的猜测）"""
    if not token:
        return None
    matched = None
    for node in db.query(Node).filter(Node.connect_type == "agent", Node.agent_token.isnot(None)).all():
        if _token_equal(node.agent_token, token):
            matched = node
    return matched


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
    if not node or node.connect_type != "agent" or not _token_equal(node.agent_token, token):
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


def _code_digest(code_dir: str) -> str:
    """计算代码目录内容摘要（文件名+大小+mtime 的 sha256，排除 .git 等）。

    不读文件内容，保证秒级响应；同一目录内容（路径+大小+修改时间）不变则摘要不变。
    """
    if not code_dir or not os.path.isdir(code_dir):
        return ""
    import hashlib
    h = hashlib.sha256()
    code_path = Path(code_dir)
    skip = {".git", "__pycache__", ".DS_Store"}
    for root, dirs, files in os.walk(code_dir):
        dirs[:] = [d for d in dirs if d not in skip]
        for f in sorted(files):
            if f == ".DS_Store":
                continue
            fp = Path(root) / f
            rel = fp.relative_to(code_path)
            try:
                st = fp.stat()
                h.update(f"{rel}\0{st.st_size}\0{int(st.st_mtime)}\n".encode())
            except OSError:
                continue
    return h.hexdigest()[:16]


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


def _update_spider_stats(db, task: TaskInstance, status: TaskStatus):
    try:
        if not task.spider_id:
            return
        spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
        if not spider:
            return
        spider.last_run_at = cn_now()
        spider.last_run_status = status.value
        if status == TaskStatus.SUCCESS:
            spider.success_count = (spider.success_count or 0) + 1
        elif status in (TaskStatus.FAILED, TaskStatus.TIMEOUT):
            spider.error_count = (spider.error_count or 0) + 1
        db.commit()
        logger.info(f"任务 {task.id} 已更新爬虫统计: {spider.name} -> {status.value}")
    except Exception as e:
        logger.error(f"更新爬虫统计失败: {e}")
        db.rollback()


# ==================== API ====================

@router.post("/register")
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
            # 原子领取：用条件 UPDATE 确保只有本节点能抢占该任务，
            # 避免多个 agent 同时读到同一 PENDING 任务导致重复执行。
            claimed = db.execute(
                update(TaskInstance)
                .where(
                    TaskInstance.id == task.id,
                    TaskInstance.status == TaskStatus.PENDING,
                )
                .values(status=TaskStatus.RUNNING,
                        started_at=task.started_at or cn_now())
            )
            db.commit()
            if claimed.rowcount == 0:
                # 已被其他 agent 抢占，继续找下一个
                continue
            return {
                "task": {
                    "task_id": task.id,
                    "spider_id": task.spider_id,
                    "spider_name": task.spider_name,
                    "entry_file": task.spider.entry_file if task.spider else None,
                    "args": (task.stats or {}).get("args"),
                    "env": (task.stats or {}).get("env"),
                    "timeout_seconds": (task.stats or {}).get("timeout_seconds"),
                    "code_digest": _code_digest(
                        existing_spider_code_dir(task.spider.project_id, task.spider_id)
                        if task.spider else ""
                    ),
                }
            }

        if not wait_seconds or _time.time() >= deadline:
            return {"task": None}
        await asyncio.sleep(2)


@router.get("/tasks/{task_id}/status")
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
    stats = task.stats or {}
    return {
        "status": task.status.value if hasattr(task.status, "value") else task.status,
        "stop_requested": bool(stats.get("stop_requested")),
    }


@router.get("/tasks/{task_id}/code")
async def agent_get_task_code(
    task_id: int,
    node_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """下载爬虫代码包（tar.gz）"""
    token = _extract_token(request)
    node = _validate_agent(db, node_id, token or "")
    task = _get_node_task(db, node, task_id)
    if not task.spider_id:
        raise HTTPException(status_code=404, detail="任务或爬虫不存在")

    spider = db.query(Spider).filter(Spider.id == task.spider_id).first()
    if not spider:
        raise HTTPException(status_code=404, detail="爬虫不存在")

    code_dir = existing_spider_code_dir(spider.project_id, spider.id)
    if not code_dir:
        raise HTTPException(status_code=400, detail="爬虫代码目录不存在")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def _exclude_git(info):
            parts = info.name.split("/")
            # 排除 .git 目录及其内容、.DS_Store、__pycache__
            for p in parts:
                if p in (".git", "__pycache__", ".DS_Store"):
                    return None
            return info
        tar.add(code_dir, arcname="code", filter=_exclude_git)

    digest = _code_digest(code_dir)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="task_{task_id}.tar.gz"',
            "X-Code-Digest": digest,
        },
    )


@router.post("/tasks/{task_id}/logs")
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
    return {"ok": True}


@router.post("/tasks/{task_id}/report")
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

    # 终态原子更新（统一经 TaskStateStore）
    from app.services.task_state_store import get_task_state_store
    updated = get_task_state_store().complete_task(
        task_id, status, cn_now(),
        data.pages_crawled or 0, data.items_scraped or 0, data.errors_count or 0,
        data.error_message, deploy_mode="agent",
        logs=data.logs, log_dir=LOGS_DIR,
    )

    if not updated:
        logger.info(f"Agent 回报任务 {task_id} 终态 {status.value}，但任务已是终态，已忽略")

    # 统计回写（仅当任务确实进入终态时）
    task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
    if task:
        _update_spider_stats(db, task, task.status if hasattr(task.status, "value") else TaskStatus(task.status))
    logger.info(
        f"Agent 任务 {task_id} 完成: {status.value}, "
        f"pages={task.pages_crawled}, items={task.items_scraped}, duration={task.duration}s"
    )
    return {"ok": True}

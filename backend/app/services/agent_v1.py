"""
Agent 协议 v1 的服务端逻辑（V3 计划 5.2；协议定稿见 docs/designs/agent-protocol-v1.md）

路由在 app/api/agent_v1/，这里只放与 HTTP 无关的部分：

- 令牌：节点令牌 ``cpn_<prefix>_<secret>``（前缀查行 + SHA-256 + hmac.compare_digest），注册令牌 ``cpe_<secret>``；
  轮换宽限；
- 版本门槛（AGENT_MIN_VERSION → 426）；
- hello / heartbeat：能力、资源、槽位；对账（少报 → LOST，多报 → kill_runs）；指令（stop / kill / pause / resume）；
- runs/claim：选择规则与原子领取、响应丢失时重发、run spec 生成；
- events：按 (run_id, attempt, seq) 去重，状态转换经 run_state；成败判定；
- logs：按字节 offset 幂等追加，单任务上限与截断；
- reaper 扩展：服务器心跳超时 → offline（写 event_outbox），超过 AGENT_LOST_GRACE_SECONDS → 其上运行判 LOST。

所有函数都接收调用方给的会话或自己开关会话；长轮询的等待期间不持有数据库连接（见 claim_once）。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import tarfile
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.time_utils import cn_now
from app.models import (
    CodeRevision, DeployMode, EventOutbox, Project, RunEvent, RunWorker, Server, ServerStatus, Spider,
    TaskInstance, TaskStatus,
)
from app.services import run_state
from app.services.crawlo_command import RUN_DIR_PLACEHOLDER, build_command_spec, project_subdir_from_names

logger = logging.getLogger(__name__)

S = TaskStatus
PROTOCOL_VERSION = 1
NODE_TOKEN_PREFIX = "cpn_"
ENROLL_TOKEN_PREFIX = "cpe_"
_PREFIX_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,63}$")

ADMIN_STATES = ("active", "draining", "maintenance", "disabled")
AGENT_STATES = ("never_enrolled", "online", "offline", "incompatible", "upgrading")
REPORTED_RUN_STATES = ("preparing", "running", "paused", "stopping", "exited")
EVENT_TYPES = ("accepted", "preparing", "started", "paused", "resumed", "finished")

# 已被 Agent 领取、Agent 理应持有的状态（PENDING 另需 claimed_at 非空）
HELD_STATUSES = (S.PENDING, S.RUNNING, S.PAUSED, S.STOPPING)
_REPO_ROOT = Path(__file__).resolve().parents[3]
# v1 协议的 Agent（发布包 / latest_agent_version 的来源）。旧协议的 agent/crawlo_agent.py（0.2.x）不能用于
# /api/agent/v1：它的版本低于 AGENT_MIN_VERSION，按 426 去下载它的 v1 Agent 会拿到旧协议的程序。
AGENT_SCRIPT = _REPO_ROOT / "agent" / "crawlo_agent_v1.py"


# ==================== 错误 ====================

class AgentError(HTTPException):
    """协议错误：响应体 {"code": 错误码, "detail": 说明, ...extra}（见协议文档第 3.4 节）"""

    def __init__(self, status_code: int, code: str, detail: str, headers: Optional[dict] = None, **extra):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code
        self.extra = extra


def _unauthorized(code: str, detail: str) -> AgentError:
    return AgentError(401, code, detail, headers={"WWW-Authenticate": "Bearer"})


# ==================== 版本 ====================

def parse_version(value: Optional[str]) -> Tuple[int, ...]:
    """'1.2.3' / 'v1.2.3rc1' → (1, 2, 3)；无法解析 → ()（视为最低）"""
    if not value:
        return ()
    nums = []
    for part in str(value).strip().lstrip("vV").split("."):
        m = re.match(r"\d+", part)
        if not m:
            break
        nums.append(int(m.group(0)))
    return tuple(nums)


def version_lt(a: Optional[str], b: Optional[str]) -> bool:
    pa, pb = parse_version(a), parse_version(b)
    n = max(len(pa), len(pb))
    return pa + (0,) * (n - len(pa)) < pb + (0,) * (n - len(pb))


def latest_agent_version() -> Optional[str]:
    try:
        text = AGENT_SCRIPT.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^AGENT_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    return m.group(1) if m else None


def version_info() -> dict:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "min_agent_version": settings.AGENT_MIN_VERSION,
        "latest_agent_version": latest_agent_version(),
    }


def upgrade_required(agent_version: Optional[str]) -> AgentError:
    info = version_info()
    return AgentError(
        426, "agent_upgrade_required",
        f"Agent 版本 {agent_version or '未知'} 低于最低要求 {settings.AGENT_MIN_VERSION}，请升级",
        release_url=f"/api/agent/v1/releases/{info['latest_agent_version'] or 'latest'}",
        **info,
    )


def check_version(agent_version: Optional[str], protocol_version: Optional[int] = None) -> None:
    if protocol_version is not None and int(protocol_version) != PROTOCOL_VERSION:
        raise AgentError(426, "protocol_unsupported",
                         f"不支持的协议版本 {protocol_version}（服务端支持 {PROTOCOL_VERSION}）", **version_info())
    if not agent_version:
        raise AgentError(400, "agent_version_required", "缺少 Agent 版本（X-Agent-Version 请求头或 agent_version 字段）")
    if version_lt(agent_version, settings.AGENT_MIN_VERSION):
        raise upgrade_required(agent_version)


# ==================== 令牌 ====================

def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest_equal(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


def new_token_prefix() -> str:
    return "".join(secrets.choice(_PREFIX_ALPHABET) for _ in range(10))


def new_node_token(prefix: str) -> str:
    return f"{NODE_TOKEN_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"


def parse_node_token(token: Optional[str]) -> Optional[str]:
    """返回前缀；格式不对返回 None"""
    if not token or not token.startswith(NODE_TOKEN_PREFIX):
        return None
    parts = token.split("_", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        return None
    return parts[1]


def issue_enroll_token(db, server: Server, ttl_seconds: Optional[int] = None) -> Tuple[str, datetime]:
    """管理员为服务器生成注册令牌：明文只返回一次；覆盖之前未用完的注册令牌。调用方提交事务。"""
    ttl = ttl_seconds or settings.AGENT_ENROLL_TOKEN_TTL_SECONDS
    token = f"{ENROLL_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    expires = cn_now() + timedelta(seconds=ttl)
    server.enroll_token_hash = sha256_hex(token)
    server.enroll_expires_at = expires
    server.enroll_agent_id = None
    return token, expires


@dataclass
class AgentPrincipal:
    server_id: int
    server_name: str
    team_id: Optional[int]
    agent_id: Optional[str]
    via_prev_token: bool = False


def authenticate(db, token: Optional[str]) -> Tuple[Server, bool]:
    """节点令牌鉴权：前缀查行，SHA-256 后常量时间比较当前令牌与（宽限期内的）旧令牌。

    新令牌首次使用时旧令牌立即失效。返回 (server, 是否用的旧令牌)。"""
    if not token:
        raise _unauthorized("token_missing", "缺少节点令牌（Authorization: Bearer cpn_...）")
    prefix = parse_node_token(token)
    server = db.query(Server).filter(Server.token_prefix == prefix).first() if prefix else None
    digest = sha256_hex(token)
    if server is None:
        _digest_equal(digest, digest)  # 不存在的前缀也做一次比较，耗时与存在时接近
        raise _unauthorized("token_invalid", "节点令牌无效")
    if _digest_equal(digest, server.token_hash):
        if server.prev_token_hash:
            server.prev_token_hash = None
            server.prev_token_expires_at = None
            db.commit()
        return server, False
    if (server.prev_token_hash and server.prev_token_expires_at and server.prev_token_expires_at > cn_now()
            and _digest_equal(digest, server.prev_token_hash)):
        return server, True
    raise _unauthorized("token_invalid", "节点令牌无效或已过期")


def enroll(db, enroll_token: Optional[str], agent_id: str, agent_version: Optional[str],
           hostname: Optional[str] = None) -> Tuple[Server, str]:
    """注册令牌换节点令牌。同一 agent_id 在注册令牌有效期内、首次 hello 之前重复调用：返回同一台服务器，
    重新签发节点令牌（之前签发的立即失效）。"""
    if not enroll_token or not enroll_token.startswith(ENROLL_TOKEN_PREFIX):
        raise _unauthorized("enroll_token_invalid", "注册令牌无效")
    if not agent_id or not AGENT_ID_RE.match(agent_id):
        raise AgentError(422, "agent_id_invalid", "agent_id 必须是 8-64 位字母、数字或 . _ : -，且以字母或数字开头")
    digest = sha256_hex(enroll_token)
    server = db.query(Server).filter(Server.enroll_token_hash == digest).first()
    if server is None or not _digest_equal(digest, server.enroll_token_hash):
        raise _unauthorized("enroll_token_invalid", "注册令牌无效或已被使用")
    if not server.enroll_expires_at or server.enroll_expires_at <= cn_now():
        raise _unauthorized("enroll_token_expired", "注册令牌已过期，请在管理后台重新生成")
    if server.enroll_agent_id and server.enroll_agent_id != agent_id:
        raise AgentError(409, "enroll_token_used", "注册令牌已被另一个 Agent 使用")
    check_version(agent_version)
    other = db.query(Server).filter(Server.agent_id == agent_id, Server.id != server.id).first()
    if other is not None:
        raise AgentError(409, "agent_id_conflict", f"agent_id 已绑定到另一台服务器（{other.name}）")

    server.enroll_agent_id = agent_id
    server.agent_id = agent_id
    server.token_prefix = server.token_prefix or new_token_prefix()
    token = new_node_token(server.token_prefix)
    server.token_hash = sha256_hex(token)
    server.prev_token_hash = None
    server.prev_token_expires_at = None
    server.agent_version = agent_version
    server.boot_id = None
    server.heartbeat_seq = None
    if server.agent_state == "never_enrolled":
        server.agent_state = "offline"  # 已注册、尚未 hello
    if hostname:
        labels = dict(server.labels or {})
        labels["hostname"] = hostname[:128]
        server.labels = labels
    db.commit()
    logger.info(f"Agent 注册: server={server.id} ({server.name}) agent_id={agent_id}")
    return server, token


def rotate_token(db, server: Server, via_prev: bool) -> Tuple[str, datetime]:
    """签发新令牌。用当前令牌调用：当前令牌进入宽限期；用宽限期内的旧令牌调用（上次轮换的响应丢失）：
    旧令牌保持原宽限期，上次签发但从未使用过的令牌作废。"""
    now = cn_now()
    token = new_node_token(server.token_prefix)
    if not via_prev:
        server.prev_token_hash = server.token_hash
        server.prev_token_expires_at = now + timedelta(seconds=settings.AGENT_TOKEN_ROTATE_GRACE_SECONDS)
    server.token_hash = sha256_hex(token)
    db.commit()
    return token, server.prev_token_expires_at


# ==================== 状态辅助 ====================

def is_draining(server: Server) -> bool:
    status = server.status.value if hasattr(server.status, "value") else server.status
    return (server.admin_state or "active") != "active" or status == ServerStatus.MAINTENANCE.value


def _status(value) -> TaskStatus:
    return value if isinstance(value, TaskStatus) else TaskStatus(value)


def _held_filter(server_id: int):
    """本服务器持有的运行：已领取的 PENDING（PREPARING）与 RUNNING / PAUSED / STOPPING"""
    return and_(
        TaskInstance.server_id == server_id,
        or_(TaskInstance.status.in_([S.RUNNING, S.PAUSED, S.STOPPING]),
            and_(TaskInstance.status == S.PENDING, TaskInstance.claimed_at.isnot(None))),
    )


def _acked_run_ids(db, pairs: Iterable[Tuple[int, int]]) -> set:
    """已收到过任意事件（即 Agent 已确认领取）的 (run_id, attempt)"""
    pairs = list(pairs)
    if not pairs:
        return set()
    rows = (db.query(RunEvent.run_id, RunEvent.attempt)
            .filter(RunEvent.run_id.in_([p[0] for p in pairs])).distinct().all())
    return {(r, a) for r, a in rows}


def _worker(db, run_id: int) -> Optional[RunWorker]:
    return db.query(RunWorker).filter(RunWorker.run_id == run_id).order_by(RunWorker.id).first()


def _ensure_worker(db, run: TaskInstance, server_id: int) -> RunWorker:
    w = _worker(db, run.id)
    if w is None:
        w = RunWorker(run_id=run.id, worker_id="w0", status=_status(run.status).value)
        db.add(w)
    w.server_id = server_id
    from app.services.log_store import get_log_store
    w.log_path = get_log_store().relative_path(run.id, w.worker_id or "w0", created_at=run.created_at)
    w.missing_reports = 0
    w.command_ack = None
    return w


# ==================== 指令与对账 ====================

def _stamp(dt: Optional[datetime]) -> int:
    return int(dt.timestamp()) if dt else 0


def stop_grace_seconds() -> int:
    """stop 指令里给 Agent 的宽限（SIGTERM 之后多久 SIGKILL）：控制面 STOPPING 宽限期的一半，至少 5 秒"""
    return max(5, int(settings.RUN_STOP_GRACE_SECONDS) // 2)


def pending_commands(db, server_id: int, now: Optional[datetime] = None) -> List[dict]:
    """由 desired_state 推导的指令；Agent 确认（acks）之前每次心跳都重发。"""
    now = now or cn_now()
    runs = db.query(TaskInstance).filter(
        TaskInstance.server_id == server_id,
        TaskInstance.status.in_([S.RUNNING, S.PAUSED, S.STOPPING]),
    ).all()
    out = []
    grace = stop_grace_seconds()
    for run in runs:
        st = _status(run.status)
        cmd = None
        if st == S.STOPPING:
            asked = run.desired_state_at
            if asked and (now - asked).total_seconds() > grace + settings.AGENT_HEARTBEAT_INTERVAL_SECONDS:
                cmd = {"type": "kill", "grace_s": 0, "reason": "stop_grace_expired"}
            else:
                cmd = {"type": "stop", "grace_s": grace,
                       "checkpoint": run.desired_state == "stop_checkpoint", "reason": "user_stop"}
        elif st == S.RUNNING and run.desired_state == "pause":
            cmd = {"type": "pause"}
        elif st == S.PAUSED and run.desired_state == "run":
            cmd = {"type": "resume"}
        if cmd is None:
            continue
        cmd_id = f"{cmd['type']}:{run.id}:{run.attempt or 1}:{_stamp(run.desired_state_at)}"
        w = _worker(db, run.id)
        if w is not None and w.command_ack == cmd_id:
            continue
        out.append({"id": cmd_id, "run_id": run.id, "attempt": run.attempt or 1, **cmd})
    return out


def apply_acks(db, server_id: int, acks: Iterable[str]) -> None:
    for cmd_id in acks or []:
        parts = str(cmd_id).split(":")
        if len(parts) != 4 or not parts[1].isdigit():
            continue
        run_id = int(parts[1])
        owned = db.query(TaskInstance.id).filter(TaskInstance.id == run_id,
                                                 TaskInstance.server_id == server_id).first()
        if not owned:
            continue
        db.execute(update(RunWorker).where(RunWorker.run_id == run_id)
                   .values(command_ack=str(cmd_id)[:128]).execution_options(synchronize_session=False))


def reconcile(db, server: Server, reported: List[dict], *, count_missing: bool = True,
              now: Optional[datetime] = None) -> Tuple[List[dict], List[int]]:
    """对账（协议文档第 9 节）。返回 (kill_runs, 本次判 LOST 的 run_id)。

    - Agent 列出、控制面不认（不存在 / 不属于本服务器 / attempt 不符 / 已终态）且 Agent 侧不是 exited → kill_runs；
    - 控制面认为本服务器持有、Agent 没有列出 → missing_reports + 1，达到 AGENT_MISSING_REPORTS_TO_LOST 判 LOST
      （领取后尚未收到任何事件的不计：领取响应可能丢失，由 claim 重发）；
    - 列出且匹配：missing_reports 清零，RUNNING / PAUSED / STOPPING 记一次心跳。
    """
    now = now or cn_now()
    kill_runs: List[dict] = []
    lost: List[int] = []
    seen: Dict[int, dict] = {}
    for item in reported or []:
        try:
            rid = int(item.get("run_id"))
        except (TypeError, ValueError):
            continue
        seen[rid] = item

    runs = {r.id: r for r in db.query(TaskInstance).filter(TaskInstance.id.in_(list(seen))).all()} if seen else {}
    live_ids = []
    for rid, item in seen.items():
        state = item.get("state")
        attempt = int(item.get("attempt") or 0)
        run = runs.get(rid)
        reason = None
        if run is None:
            reason = "unknown"
        elif run.server_id != server.id:
            reason = "not_assigned"
        elif attempt != (run.attempt or 1):
            reason = "attempt_mismatch"
        else:
            st = _status(run.status)
            if st in run_state.TERMINAL_STATUSES:
                reason = st.value
            elif st == S.PENDING and run.claimed_at is None:
                reason = "not_claimed"
        if reason is None:
            live_ids.append(rid)
            continue
        if state == "exited":
            continue  # 进程已结束：Agent 收到事件 409 后自行丢弃，不需要指令
        kill_runs.append({"run_id": rid, "attempt": attempt,
                          "action": "cancel" if state == "preparing" else "kill", "reason": reason})

    if live_ids:
        db.execute(update(RunWorker).where(RunWorker.run_id.in_(live_ids))
                   .values(missing_reports=0, last_heartbeat_at=now).execution_options(synchronize_session=False))
        db.execute(update(TaskInstance)
                   .where(TaskInstance.id.in_(live_ids), TaskInstance.status.in_([S.RUNNING, S.PAUSED, S.STOPPING]))
                   .values(last_heartbeat_at=now).execution_options(synchronize_session=False))

    if count_missing:
        held = db.query(TaskInstance).filter(_held_filter(server.id)).all()
        missing = [r for r in held if r.id not in seen]
        acked = _acked_run_ids(db, [(r.id, r.attempt or 1) for r in missing])
        threshold = max(1, int(settings.AGENT_MISSING_REPORTS_TO_LOST))
        for run in missing:
            if (run.id, run.attempt or 1) not in acked:
                continue
            w = _worker(db, run.id)
            if w is None:
                w = _ensure_worker(db, run, server.id)
            w.missing_reports = (w.missing_reports or 0) + 1
            db.flush()
            if w.missing_reports >= threshold:
                db.commit()
                if run_state.finish_run(
                    db, run.id, set(HELD_STATUSES), S.LOST, failure_class="agent_missing",
                    error_message=f"Agent 连续 {w.missing_reports} 次心跳没有上报该任务，判定失联",
                ):
                    lost.append(run.id)
    return kill_runs, lost


def touch_online(db, server: Server, now: datetime) -> None:
    prev = server.agent_state
    server.agent_state = "online"
    server.last_heartbeat_at = now
    if prev in ("offline", "upgrading", "incompatible"):
        db.add(EventOutbox(type="server.online", created_at=now,
                           payload={"server_id": server.id, "name": server.name, "from": prev, "at": now.isoformat()}))


def hello(db, server: Server, data: dict) -> dict:
    now = cn_now()
    if data.get("agent_id") != server.agent_id:
        raise AgentError(409, "agent_id_mismatch", "agent_id 与注册时不一致，请重新注册")
    agent_version = data.get("agent_version")
    try:
        check_version(agent_version, data.get("protocol_version"))
    except AgentError as e:
        if e.status_code == 426:
            server.agent_state = "incompatible"
            server.agent_version = agent_version
            server.protocol_version = data.get("protocol_version")
            server.last_heartbeat_at = now
            db.commit()
        raise
    server.agent_version = agent_version
    server.protocol_version = data.get("protocol_version") or PROTOCOL_VERSION
    server.boot_id = data["boot_id"]
    server.heartbeat_seq = None
    caps = dict(data.get("capabilities") or {})
    for key in ("hostname", "os", "os_version", "arch"):
        if data.get(key):
            caps[key] = data[key]
    server.capabilities = caps
    if data.get("os"):
        server.os_type = str(data["os"])[:64]
    if data.get("os_version"):
        server.os_version = str(data["os_version"])[:128]
    if data.get("slots_total") is not None:
        server.slots_reported = int(data["slots_total"])
    if data.get("resources") is not None:
        _apply_resources(server, data["resources"])
    # 注册令牌在节点令牌首次 hello 后失效
    server.enroll_token_hash = None
    server.enroll_expires_at = None
    server.enroll_agent_id = None
    touch_online(db, server, now)
    db.flush()
    kill_runs, lost = reconcile(db, server, data.get("runs") or [], now=now)
    commands = pending_commands(db, server.id, now)
    db.commit()
    return _control_response(server, commands, kill_runs, now)


def heartbeat(db, server: Server, data: dict, agent_version: Optional[str]) -> dict:
    now = cn_now()
    if not server.boot_id or data.get("boot_id") != server.boot_id:
        raise AgentError(409, "hello_required", "boot_id 与最近一次 hello 不一致，请先调用 hello")
    version = agent_version or server.agent_version
    if not version:
        raise AgentError(400, "agent_version_required", "缺少 Agent 版本（X-Agent-Version 请求头或 agent_version 字段）")
    # 版本过低时心跳照常接受（运行中的任务继续上报，不因失联被判 LOST），
    # 只把服务器标为 incompatible、在响应里要求升级；领取新任务仍返回 426。
    outdated = version_lt(version, settings.AGENT_MIN_VERSION)
    seq = int(data["seq"])
    stale = server.heartbeat_seq is not None and seq <= int(server.heartbeat_seq)
    kill_runs: List[dict] = []
    if not stale:
        server.heartbeat_seq = seq
        touch_online(db, server, now)
        if outdated:
            server.agent_state = "incompatible"
        if data.get("resources") is not None:
            _apply_resources(server, data["resources"])
        slots = data.get("slots") or {}
        if slots.get("total") is not None:
            server.slots_reported = int(slots["total"])
        apply_acks(db, server.id, data.get("acks") or [])
        db.flush()
        kill_runs, _ = reconcile(db, server, data.get("runs") or [], now=now)
    commands = pending_commands(db, server.id, now)
    db.commit()
    resp = _control_response(server, commands, kill_runs, now)
    resp["stale"] = stale
    resp["upgrade_required"] = outdated
    return resp


def _apply_resources(server: Server, resources: dict) -> None:
    if not isinstance(resources, dict):
        return
    server.resources = resources
    for src, dst in (("cpu_count", "cpu_cores"), ("memory_total", "memory_total"), ("disk_total", "disk_total")):
        if isinstance(resources.get(src), (int, float)):
            setattr(server, dst, int(resources[src]))


def _control_response(server: Server, commands: List[dict], kill_runs: List[dict], now: datetime) -> dict:
    return {
        "server_id": server.id,
        "server_name": server.name,
        "server_time": now.isoformat(),
        "heartbeat_interval_s": settings.AGENT_HEARTBEAT_INTERVAL_SECONDS,
        "claim_wait_s": settings.AGENT_CLAIM_MAX_WAIT_SECONDS,
        "admin_state": server.admin_state,
        "drain": is_draining(server),
        "commands": commands,
        "kill_runs": kill_runs,
        "limits": {
            "log_chunk_max_bytes": settings.AGENT_LOG_CHUNK_MAX_BYTES,
            "run_log_max_bytes": settings.AGENT_RUN_LOG_MAX_BYTES,
        },
        **version_info(),
    }


# ==================== 领取 ====================

_CLAIM_LOCK = threading.Lock()
_CWD_CACHE: Dict[str, str] = {}


def server_capacity(server: Server) -> int:
    if server.slots_total and server.slots_total > 0:
        return int(server.slots_total)
    if server.slots_reported and server.slots_reported > 0:
        return int(server.slots_reported)
    return 1


def required_runtime(run: TaskInstance) -> str:
    """P2：一律 venv（Docker 运行时的选择规则见协议文档"待定"）"""
    return "venv"


def capability_ok(server: Server, run: TaskInstance) -> bool:
    caps = server.capabilities or {}
    runtimes = caps.get("runtimes") or ["venv"]
    return required_runtime(run) in runtimes


def target_matches(server: Server, run: TaskInstance) -> bool:
    """运行目标与服务器是否匹配（创建入口 POST /runs 写 run.target）。

    - ``{"server_id": n}``：由 candidate_filter 的 ``server_id = S`` 保证，这里恒真；
    - ``{"labels": {...}}``：服务器 labels 必须包含全部键值（值按字符串比较）；
    - ``{"any": true}`` / 空（旧数据、测试直接落库的运行）：恒真。
    标签在 Python 侧判断（JSON 查询两种方言不通用）；候选每次最多 20 个，不匹配的跳过。"""
    target = run.target if isinstance(run.target, dict) else None
    wanted = target.get("labels") if target else None
    if not isinstance(wanted, dict) or not wanted:
        return True
    have = server.labels if isinstance(server.labels, dict) else {}
    return all(k in have and str(have[k]) == str(v) for k, v in wanted.items())


def _spider_has_room(db, run: TaskInstance) -> bool:
    if not run.spider_id:
        return True
    spider = db.query(Spider).filter(Spider.id == run.spider_id)
    spider = spider.with_for_update().first()  # MySQL：同一爬虫的领取串行化；SQLite 忽略
    limit = (spider.max_concurrent or 0) if spider else 0
    if limit <= 0:
        return True
    active = db.query(func.count(TaskInstance.id)).filter(
        TaskInstance.spider_id == run.spider_id,
        TaskInstance.id != run.id,
        or_(TaskInstance.status.in_([S.RUNNING, S.PAUSED, S.STOPPING]),
            and_(TaskInstance.status == S.PENDING, TaskInstance.claimed_at.isnot(None))),
    ).scalar() or 0
    return active < limit


def candidate_filter(server: Server):
    """可被该服务器领取的 QUEUED 运行（协议文档 6.1）。

    本机服务器（is_local，跑在控制面所在机器上）只领取明确指定给它的运行，不参与标签 / 任意目标的匹配
    （它等同于本地执行器，仅管理员可用，见 run_service）。"""
    if server.is_local:
        target = TaskInstance.server_id == server.id
    else:
        target = or_(
            TaskInstance.server_id == server.id,
            and_(TaskInstance.server_id.is_(None), TaskInstance.node_id.is_(None),
                 TaskInstance.deploy_mode == DeployMode.AGENT),
        )
    conds = [TaskInstance.status == S.PENDING, TaskInstance.claimed_at.is_(None), target]
    if server.team_id is not None:
        conds.append(TaskInstance.team_id == server.team_id)
    return and_(*conds)


def _cwd_rel(rev: CodeRevision, path: Path) -> str:
    if rev.digest in _CWD_CACHE:
        return _CWD_CACHE[rev.digest]
    try:
        with tarfile.open(path, "r:gz") as tar:
            rel = project_subdir_from_names(tar.getnames())
    except (OSError, tarfile.TarError) as e:
        logger.warning(f"读取代码包 {rev.digest[:12]} 成员失败: {e}")
        rel = ""
    _CWD_CACHE[rev.digest] = rel
    return rel


def _revision_for(db, run: TaskInstance) -> Optional[CodeRevision]:
    from app.services import code_revision as revisions
    rev = revisions.get_revision(db, run.revision_id)
    if rev is None and run.spider is not None:
        try:
            # V3 P3：优先项目当前版本；没有时回退按爬虫目录打包（P1/P2 兼容）
            project = db.query(Project).filter(Project.id == run.spider.project_id).first()
            if project is not None and project.current_revision_id:
                rev = revisions.get_revision(db, project.current_revision_id)
            if rev is None:
                rev = revisions.snapshot_spider(db, run.spider)
            run.revision_id = rev.id
            db.commit()
        except Exception as e:
            logger.warning(f"[run {run.id}] 解析代码版本失败: {e}")
            db.rollback()
            return None
    return rev


def build_run_spec(db, run: TaskInstance) -> dict:
    """run spec（协议文档第 7 节）。代码包不可用时抛 RevisionUnavailable / ValueError。"""
    from app.services import code_revision as revisions

    rev = _revision_for(db, run)
    if rev is None:
        raise revisions.RevisionUnavailable("任务没有可用的代码版本")
    path = revisions.ensure_available(rev)
    spider = run.spider
    entry_file = spider.entry_file if spider else None
    command = build_command_spec(
        (spider.name if spider is not None else "") or run.spider_name or "",
        entry_file,
        settings=run.settings if isinstance(run.settings, dict) else None,
        spider_args=run.spider_args if isinstance(run.spider_args, dict) else None,
        legacy_args=run.legacy_args,
        fresh=(run.trigger or "manual") != "resume",
        forced_settings={"STATS_RECORD_DIR": f"{RUN_DIR_PLACEHOLDER}/stats", "CRON_ENABLED": False},
    )
    timeout = int(run.timeout_seconds or 0)
    # V3 P3：env 里的 secret:<name> 引用在构造 run spec（领取时）解析为真实值；
    # 只放进发往 Agent 的 spec，不写回 run.env。解析失败抛 ValueError（_spec_or_fail 记为 env_error）。
    from app.services.run_params import resolve_run_env
    env = resolve_run_env(db, run)
    env.update({
        "CRAWLOPILOT_RUN_ID": str(run.id),
        "CRAWLOPILOT_RUN_ATTEMPT": str(run.attempt or 1),
        "CRAWLOPILOT_TASK_TIMEOUT": str(timeout),
    })
    return {
        "run_id": run.id,
        "attempt": run.attempt or 1,
        "claimed_at": run.claimed_at.isoformat() if run.claimed_at else None,
        "project_id": run.project_id,
        "spider_id": run.spider_id,
        "team_id": run.team_id,
        "spider": run.spider_name,
        "mode": run.distribution_mode or "standalone",
        "desired_state": run.desired_state or "run",
        "command": command,
        "cwd_rel": _cwd_rel(rev, path) if command["kind"] == "crawlo" else "",
        "env": env,
        "runtime": {
            "kind": required_runtime(run),
            "python": None,
            "crawlo_version": run.crawlo_version,
            "requirements_digest": rev.requirements_digest,
        },
        "artifact": {
            "sha256": rev.digest,
            "url": f"/api/agent/v1/artifacts/{rev.digest}",
            "size": rev.size if rev.size is not None else path.stat().st_size,
            "format": "tar.gz",
            "root": "code",
        },
        "limits": {
            "timeout_s": timeout,
            "stop_grace_s": stop_grace_seconds(),
            "memory": run.memory_limit,
            "cpus": run.cpu_limit,
            "log_max_bytes": settings.AGENT_RUN_LOG_MAX_BYTES,
        },
    }


def _spec_or_fail(db, run: TaskInstance) -> Optional[dict]:
    from app.services import code_revision as revisions
    try:
        return build_run_spec(db, run)
    except (revisions.RevisionUnavailable, ValueError) as e:
        db.rollback()
        run_state.finish_run(db, run.id, {S.PENDING}, S.FAILED, failure_class="env_error",
                             error_message=f"无法生成运行规格: {e}")
        return None


def claim_once(session_factory, server_id: int, slots_free: Optional[int],
               holding: Iterable[Tuple[int, int]]) -> dict:
    """一次领取尝试（单独开关会话）。返回 {"run": spec|None, "redelivered": bool, "drain": bool}。"""
    db = session_factory()
    try:
        server = db.get(Server, server_id)
        if server is None:
            raise _unauthorized("token_invalid", "服务器已删除")
        if not server.boot_id:
            raise AgentError(409, "hello_required", "请先调用 hello")
        if is_draining(server):
            return {"run": None, "redelivered": False, "drain": True}
        holding = {(int(r), int(a)) for r, a in holding}

        # 1) 响应丢失重发：已领取、尚无任何事件、Agent 没说自己持有
        unacked = db.query(TaskInstance).filter(
            TaskInstance.server_id == server.id, TaskInstance.status == S.PENDING,
            TaskInstance.claimed_at.isnot(None),
        ).order_by(TaskInstance.claimed_at, TaskInstance.id).all()
        unacked = [r for r in unacked if (r.id, r.attempt or 1) not in holding]
        acked = _acked_run_ids(db, [(r.id, r.attempt or 1) for r in unacked])
        for run in unacked:
            if (run.id, run.attempt or 1) in acked:
                continue
            spec = _spec_or_fail(db, run)
            if spec is not None:
                return {"run": spec, "redelivered": True, "drain": False}

        # 2) 容量
        held = db.query(func.count(TaskInstance.id)).filter(_held_filter(server.id)).scalar() or 0
        free = server_capacity(server) - held
        if slots_free is not None:
            free = min(free, int(slots_free))
        if free <= 0:
            return {"run": None, "redelivered": False, "drain": False}

        # 3) 候选：本服务器指定的优先，其次按排队先后
        candidates = db.query(TaskInstance).filter(candidate_filter(server)).order_by(
            (TaskInstance.server_id.is_(None)).asc(),
            func.coalesce(TaskInstance.queued_at, TaskInstance.created_at).asc(), TaskInstance.id.asc(),
        ).limit(20).all()
        for run in candidates:
            if not capability_ok(server, run) or not target_matches(server, run):
                continue
            with _CLAIM_LOCK:
                db.commit()  # 结束旧快照，锁爬虫行后再计数
                if not _spider_has_room(db, run):
                    db.rollback()
                    continue
                now = cn_now()
                res = db.execute(
                    update(TaskInstance)
                    .where(TaskInstance.id == run.id, TaskInstance.status == S.PENDING,
                           TaskInstance.claimed_at.is_(None),
                           or_(TaskInstance.server_id.is_(None), TaskInstance.server_id == server.id))
                    .values(server_id=server.id, server_name=server.name, claimed_at=now,
                            last_heartbeat_at=now, deploy_mode=DeployMode.AGENT)
                    .execution_options(synchronize_session=False)
                )
                if res.rowcount != 1:
                    db.rollback()
                    continue
                db.refresh(run)
                _ensure_worker(db, run, server.id)
                db.add(EventOutbox(type="run.claimed", created_at=now, payload={
                    "run_id": run.id, "attempt": run.attempt or 1, "server_id": server.id,
                    "spider_id": run.spider_id, "team_id": run.team_id, "at": now.isoformat()}))
                db.commit()
            spec = _spec_or_fail(db, run)
            if spec is not None:
                logger.info(f"[run {run.id}] 由服务器 {server.id} 领取")
                return {"run": spec, "redelivered": False, "drain": False}
        return {"run": None, "redelivered": False, "drain": False}
    finally:
        db.close()


# ==================== 租约与事件 ====================

def owned_run(db, server_id: int, run_id: int) -> TaskInstance:
    run = db.get(TaskInstance, int(run_id))
    if run is None or run.server_id != server_id:
        raise AgentError(409, "lease_lost", "任务不属于本服务器（或不存在）", run_status=None)
    return run


def _lease_check(run: TaskInstance, attempt: int) -> None:
    st = _status(run.status)
    if attempt != (run.attempt or 1):
        raise AgentError(409, "lease_lost", f"attempt 不匹配（当前 {run.attempt or 1}）", run_status=st.value)
    if st in run_state.TERMINAL_STATUSES:
        raise AgentError(409, "lease_lost", f"任务已是终态 {st.value}", run_status=st.value)
    if st == S.PENDING and run.claimed_at is None:
        raise AgentError(409, "lease_lost", "任务未被领取", run_status=st.value)


def success_reasons() -> List[str]:
    return [r.strip() for r in (settings.AGENT_SUCCESS_REASONS or "").split(",") if r.strip()]


def reason_is_success(reason: Optional[str]) -> bool:
    if reason is None:
        return True  # 没有统计记录（旧版 Crawlo / 统计文件缺失）：只按退出码判定，见协议文档"待定"
    for pat in success_reasons():
        if pat.endswith("*") and reason.startswith(pat[:-1]):
            return True
        if reason == pat:
            return True
    return False


_STAT_KEYS = {
    "requests": ("request_scheduler_count", "downloader/request_count", "request_count"),
    "responses": ("response_received_count", "downloader/response_count"),
    "items": ("item_successful_count", "items_scraped", "item_scraped_count"),
    "errors": ("log_count/ERROR", "downloader/exception_count", "spider_exceptions"),
    "bytes": ("response_total_bytes", "downloader/response_bytes"),
}


def normalize_stats(stats: Any) -> Optional[dict]:
    """接受 Crawlo 统计记录整份（{"spider","timestamp","stats":{...}}）或其中的 stats；去掉 1.7 的 crawlo: 前缀"""
    if not isinstance(stats, dict):
        return None
    if isinstance(stats.get("stats"), dict) and ("spider" in stats or "timestamp" in stats):
        stats = stats["stats"]
    return {(k[7:] if isinstance(k, str) and k.startswith("crawlo:") else k): v for k, v in stats.items()}


def stat_columns(stats: Optional[dict]) -> dict:
    out = {}
    if not stats:
        return out
    for col, keys in _STAT_KEYS.items():
        for key in keys:
            v = stats.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[col] = int(v)
                break
    return out


def judge_finished(current: TaskStatus, data: dict) -> Tuple[TaskStatus, dict]:
    """finished 事件 → (目标状态, 附加字段)。规则见协议文档 8.3。"""
    exit_code = data.get("exit_code")
    stats = normalize_stats(data.get("stats"))
    reason = data.get("reason") or (stats or {}).get("reason")
    failure_class = data.get("failure_class")
    fields: Dict[str, Any] = {"exit_code": exit_code}
    if reason:
        fields["finish_reason"] = str(reason)[:64]
    if stats is not None:
        fields["stats"] = stats
        cols = stat_columns(stats)
        fields.update(cols)
        fields["pages_crawled"] = cols.get("responses", 0)
        fields["items_scraped"] = cols.get("items", 0)
        fields["errors_count"] = cols.get("errors", 0)
    if data.get("error_message"):
        fields["error_message"] = str(data["error_message"])[:4000]

    if current == S.STOPPING or data.get("stopped"):
        return S.CANCELLED, fields
    if failure_class == "env_error":
        fields["failure_class"] = "env_error"
        return S.FAILED, fields
    if data.get("timed_out") or failure_class == "timeout":
        fields["failure_class"] = "timeout"
        return S.TIMEOUT, fields
    if exit_code == 0 and reason_is_success(reason):
        return S.SUCCESS, fields
    if failure_class:
        fields["failure_class"] = str(failure_class)[:32]
    elif exit_code not in (None, 0):
        fields["failure_class"] = "exit_code"
    else:
        fields["failure_class"] = "crawl_error"
        fields.setdefault("error_message", f"退出码 {exit_code}，结束原因 {reason}（不属于正常结束）")
    return S.FAILED, fields


def _apply_event(db, run: TaskInstance, ev: dict) -> str:
    """应用一条事件（已插入 RunEvent、未提交）。返回 outcome：applied | ignored。"""
    etype = ev["type"]
    data = ev.get("data") or {}
    st = _status(run.status)
    rid = run.id
    if etype == "accepted":
        db.commit()
        return "applied"
    if etype == "preparing":
        db.execute(update(TaskInstance).where(TaskInstance.id == rid)
                   .values(last_heartbeat_at=cn_now()).execution_options(synchronize_session=False))
        db.commit()
        return "applied"
    if etype == "started":
        fields = {}
        if isinstance(data.get("pid"), int):
            fields["process_id"] = data["pid"]
        if st == S.PENDING:
            ok = run_state.transition(db, rid, {S.PENDING}, S.RUNNING, **fields)
            return "applied" if ok else "ignored"
        db.commit()
        return "ignored"
    if etype == "paused":
        ok = st == S.RUNNING and run_state.transition(db, rid, {S.RUNNING}, S.PAUSED)
        if not ok:
            db.commit()
        return "applied" if ok else "ignored"
    if etype == "resumed":
        ok = st == S.PAUSED and run_state.transition(db, rid, {S.PAUSED}, S.RUNNING)
        if not ok:
            db.commit()
        return "applied" if ok else "ignored"
    if etype == "finished":
        to, fields = judge_finished(st, data)
        if st == S.PENDING and to != S.FAILED and to != S.CANCELLED:
            # 进程启动过但 started 事件没有单独上报（启动即退出）：先进 RUNNING
            run_state.transition(db, rid, {S.PENDING}, S.RUNNING, commit=False)
            st = S.RUNNING
        error_message = fields.pop("error_message", None)
        from_set = {s for s in (S.PENDING, S.RUNNING, S.PAUSED, S.STOPPING) if to in run_state.ALLOWED[s]}
        if st == S.STOPPING:
            fields.pop("failure_class", None)
        ok = run_state.finish_run(db, rid, from_set, to, error_message=error_message, **fields)
        if ok:
            w = _worker(db, rid)
            if w is not None and data.get("exit_code") is not None:
                w.exit_code = data["exit_code"]
                db.commit()
        return "applied" if ok else "ignored"
    db.commit()
    return "ignored"


def post_events(db, server_id: int, run_id: int, attempt: int, events: List[dict]) -> dict:
    run = owned_run(db, server_id, run_id)
    results = []
    for ev in sorted(events, key=lambda e: int(e["seq"])):
        seq = int(ev["seq"])
        exists = db.query(RunEvent.outcome).filter(
            RunEvent.run_id == run.id, RunEvent.attempt == attempt, RunEvent.seq == seq).first()
        if exists is not None:
            results.append({"seq": seq, "result": "duplicate"})
            continue
        db.refresh(run)
        _lease_check(run, attempt)
        max_seq = db.query(func.max(RunEvent.seq)).filter(
            RunEvent.run_id == run.id, RunEvent.attempt == attempt).scalar()
        row = RunEvent(run_id=run.id, attempt=attempt, seq=seq, type=ev["type"], server_id=server_id,
                       payload=ev.get("data") or None, agent_at=(ev.get("at") or None) and str(ev["at"])[:40],
                       created_at=cn_now())
        db.add(row)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            results.append({"seq": seq, "result": "duplicate"})
            continue
        if max_seq is not None and seq < max_seq:
            row.outcome = "stale"
            db.commit()
            results.append({"seq": seq, "result": "stale"})
            continue
        row.outcome = "applied"
        outcome = _apply_event(db, run, ev)
        if outcome != "applied":
            db.execute(update(RunEvent).where(RunEvent.run_id == run.id, RunEvent.attempt == attempt,
                                              RunEvent.seq == seq)
                       .values(outcome=outcome).execution_options(synchronize_session=False))
            db.commit()
        results.append({"seq": seq, "result": outcome})
    db.refresh(run)
    return {"results": results, "run_status": _status(run.status).value, "desired_state": run.desired_state}


# ==================== 日志 ====================

_LOG_LOCKS: Dict[int, threading.Lock] = {}
_LOG_LOCKS_GUARD = threading.Lock()
TRUNCATED_MARKER = "\n[CrawloPilot] 日志超过单任务上限 {limit} 字节，之后的内容已丢弃\n"


def _log_lock(run_id: int) -> threading.Lock:
    with _LOG_LOCKS_GUARD:
        return _LOG_LOCKS.setdefault(run_id, threading.Lock())


def append_logs(db, server_id: int, run_id: int, attempt: int, offset: int, body: bytes) -> dict:
    """按字节 offset 幂等追加（协议文档 8.4）。逻辑 offset 存 run_worker.log_bytes（含截断后丢弃的部分）。
    实际存储走 LogStore（services/log_store.py）。"""
    from app.services.log_store import LogOffsetError, get_log_store

    run = owned_run(db, server_id, run_id)
    if attempt != (run.attempt or 1):
        raise AgentError(409, "lease_lost", f"attempt 不匹配（当前 {run.attempt or 1}）",
                         run_status=_status(run.status).value)
    if len(body) > settings.AGENT_LOG_CHUNK_MAX_BYTES:
        raise AgentError(413, "log_chunk_too_large", f"单次最多 {settings.AGENT_LOG_CHUNK_MAX_BYTES} 字节",
                         max_bytes=settings.AGENT_LOG_CHUNK_MAX_BYTES)
    limit = int(settings.AGENT_RUN_LOG_MAX_BYTES)
    store = get_log_store()
    with _log_lock(run.id):
        w = _worker(db, run.id) or _ensure_worker(db, run, server_id)
        db.flush()
        worker = w.worker_id or "w0"
        current = w.log_bytes
        if current is None:
            current = store.size(run.id, worker, created_at=run.created_at)
        current = int(current)
        if offset > current:
            db.rollback()
            raise AgentError(409, "log_offset_mismatch", f"offset {offset} 超过已接收的 {current} 字节",
                             expected_offset=current)
        try:
            result = store.append(run.id, worker, offset, body, received=current, created_at=run.created_at)
        except LogOffsetError as e:
            db.rollback()
            raise AgentError(409, "log_offset_mismatch", f"offset {offset} 超过已接收的 {e.expected} 字节",
                             expected_offset=e.expected)
        new = result.next_offset
        if new != current:
            res = db.execute(update(RunWorker).where(RunWorker.id == w.id)
                             .values(log_bytes=new).execution_options(synchronize_session=False))
            db.commit()
            if not res.rowcount:  # pragma: no cover
                raise AgentError(409, "log_offset_mismatch", "并发写入冲突，请重试", expected_offset=current)
        else:
            db.commit()
        truncated = result.truncated or new > limit
    return {"next_offset": new, "truncated": truncated}


# ==================== 代码包 ====================

def artifact_for_server(db, server_id: int, digest: str) -> Path:
    """只允许下载被本服务器某个活跃运行引用的代码包"""
    from app.services import code_revision as revisions
    if not re.fullmatch(r"[0-9a-f]{64}", digest or ""):
        raise AgentError(404, "artifact_not_found", "代码包不存在")
    rev = (db.query(CodeRevision)
           .join(TaskInstance, TaskInstance.revision_id == CodeRevision.id)
           .filter(CodeRevision.digest == digest, TaskInstance.server_id == server_id,
                   TaskInstance.status.in_(list(run_state.ACTIVE_STATUSES)))
           .first())
    if rev is None:
        raise AgentError(404, "artifact_not_found", "代码包不存在或不属于本服务器的活跃任务")
    try:
        return revisions.ensure_available(rev)
    except revisions.RevisionUnavailable as e:
        raise AgentError(410, "artifact_gone", str(e))


# ==================== reaper 扩展 ====================

def reap_servers(db, now: Optional[datetime] = None) -> Dict[str, List[int]]:
    """服务器心跳超时 → offline（写 server.offline 事件）；超过 AGENT_LOST_GRACE_SECONDS → 其上运行判 LOST。"""
    now = now or cn_now()
    out: Dict[str, List[int]] = {"server_offline": [], "server_lost": []}
    offline_after = settings.AGENT_OFFLINE_AFTER_SECONDS
    if offline_after and offline_after > 0:
        cutoff = now - timedelta(seconds=offline_after)
        stale = and_(Server.agent_state == "online",
                     or_(Server.last_heartbeat_at.is_(None), Server.last_heartbeat_at < cutoff))
        for sid, name, beat in db.query(Server.id, Server.name, Server.last_heartbeat_at).filter(stale).all():
            res = db.execute(update(Server).where(Server.id == sid, stale).values(agent_state="offline")
                             .execution_options(synchronize_session=False))
            if res.rowcount:
                db.add(EventOutbox(type="server.offline", created_at=now, payload={
                    "server_id": sid, "name": name, "last_heartbeat_at": beat.isoformat() if beat else None,
                    "at": now.isoformat()}))
                db.commit()
                out["server_offline"].append(sid)
    grace = settings.AGENT_LOST_GRACE_SECONDS
    if grace and grace > 0:
        cutoff = now - timedelta(seconds=grace)
        dead = select(Server.id).where(Server.agent_state != "online",
                                       or_(Server.last_heartbeat_at.is_(None), Server.last_heartbeat_at < cutoff))
        cond = TaskInstance.server_id.in_(dead)
        live = [S.RUNNING, S.PAUSED, S.STOPPING]
        ids = [r for (r,) in db.query(TaskInstance.id).filter(TaskInstance.status.in_(live), cond).all()]
        for rid in ids:
            if run_state.finish_run(db, rid, set(live), S.LOST, where=cond, failure_class="server_lost",
                                    error_message=f"服务器失联超过 {grace}s，判定任务丢失"):
                out["server_lost"].append(rid)
    return out


def online_server_ids():
    return select(Server.id).where(Server.agent_state == "online")

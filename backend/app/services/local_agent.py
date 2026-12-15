"""
本机 Agent（V3 P2，计划 3.2 / 第 7 节"本机 Agent 取代本地执行器"）

"本机服务器"是 ``server.is_local = true`` 的一台服务器，代表控制面所在机器上运行的 Agent v1
（compose 的 ``local-agent`` 服务，或 ``start-dev.sh --with-local-agent`` 起的子进程）。

- ``ensure_local_server``：库里没有就创建（全平台共享、仅管理员可作为目标、不参与标签 / 任意目标匹配）；
- ``prepare_enroll_token``：还没注册时生成注册令牌写到文件（幂等：文件里已有仍然有效的令牌就沿用）；
  已注册时什么都不写（Agent 状态目录里已有节点令牌）。``reenroll=True`` 吊销旧令牌并重新签发
  （Agent 状态卷丢失后使用）。
由 ``scripts/setup_local_agent.py`` 调用。
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta
from pathlib import Path
from typing import Optional

from app.core.time_utils import cn_now
from app.models import Server, ServerStatus

logger = logging.getLogger(__name__)

DEFAULT_ENROLL_TTL_SECONDS = 7 * 86400
# 文件里的令牌剩余有效期不足该值时重新签发
MIN_REMAINING_SECONDS = 600


class LocalAgentError(RuntimeError):
    pass


def ensure_local_server(db, name: str, host: Optional[str] = None) -> tuple:
    """返回 (server, created)。已有 is_local 服务器时直接返回（名称不同也沿用）；同名的非本机服务器存在时报错。"""
    server = db.query(Server).filter(Server.is_local.is_(True)).order_by(Server.id).first()
    if server is not None:
        return server, False
    same = db.query(Server).filter(Server.name == name).first()
    if same is not None:
        raise LocalAgentError(f"已存在名为 {name!r} 的服务器且不是本机服务器，请用 --name 指定其他名称")
    now = cn_now()
    server = Server(
        name=name,
        host=host or "localhost",
        description="控制面本机的 Agent（scripts/setup_local_agent.py 创建）",
        status=ServerStatus.UNKNOWN,
        team_id=None,
        is_local=True,
        admin_state="active",
        agent_state="never_enrolled",
        labels={"local": "true"},
        slots_total=0,
        created_at=now,
        updated_at=now,
    )
    db.add(server)
    db.commit()
    db.refresh(server)
    logger.info(f"创建本机服务器 {server.name}（id={server.id}）")
    return server, True


def _token_in_file_valid(server: Server, token_file: Path) -> bool:
    from app.services.agent_v1 import sha256_hex

    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not token or not server.enroll_token_hash or server.enroll_token_hash != sha256_hex(token):
        return False
    if server.enroll_agent_id:
        return False  # 已被某个 Agent 用过
    return bool(server.enroll_expires_at and server.enroll_expires_at > cn_now() + timedelta(seconds=MIN_REMAINING_SECONDS))


def _write_secret(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (text + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def prepare_enroll_token(db, server: Server, token_file: Path, *, reenroll: bool = False,
                         ttl_seconds: int = DEFAULT_ENROLL_TTL_SECONDS) -> str:
    """按需生成注册令牌写入 token_file。返回动作：``enrolled``（已注册，未写文件）/ ``reused`` / ``issued``。"""
    from app.services.agent_v1 import issue_enroll_token
    from app.services.server_service import revoke_tokens

    token_file = Path(token_file)
    if reenroll:
        revoke_tokens(server)
        db.commit()
    elif server.token_hash:
        return "enrolled"
    elif _token_in_file_valid(server, token_file):
        return "reused"
    token, expires = issue_enroll_token(db, server, ttl_seconds=ttl_seconds)
    db.commit()
    _write_secret(token_file, token)
    logger.info(f"本机服务器 {server.name} 的注册令牌已写入 {token_file}（有效期至 {expires}）")
    return "issued"

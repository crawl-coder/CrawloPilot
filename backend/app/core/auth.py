"""
统一认证（V3 P1）

REST、WebSocket、/metrics 都调用 authenticate_token(db, token) -> Principal：
- `cpt_<prefix>_<secret>`：API Token。库里按 prefix 查行，比对 SHA-256；吊销、过期、所有者不是启用状态、
  限定的团队已不再包含该用户时一律无效。
- 其他：登录签发的 JWT。载荷里的 ver 必须等于 user.token_version（改密 / 登出 / 禁用 / 重置密码时加一）。

失败抛 AuthError（code 供前端区分，HTTP 层统一转成 401）。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import string
from datetime import timedelta
from functools import lru_cache
from typing import Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import Principal
from app.core.security import decode_access_token
from app.core.time_utils import cn_now

API_TOKEN_PREFIX = "cpt_"
_PREFIX_ALPHABET = string.ascii_lowercase + string.digits
# last_used_at 的写入节流：同一个 token 一分钟内只写一次
_LAST_USED_THROTTLE = timedelta(seconds=60)


class AuthError(Exception):
    def __init__(self, code: str, message: str = "Could not validate credentials"):
        super().__init__(message)
        self.code = code
        self.message = message


# ==================== 来源 IP ====================

@lru_cache(maxsize=8)
def _trusted_networks(raw: str):
    nets = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            continue
    return tuple(nets)


def _is_trusted(ip: Optional[str]) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _trusted_networks(settings.TRUSTED_PROXIES))


def client_ip_from(peer: Optional[str], forwarded_for: Optional[str]) -> str:
    """来源 IP：直接来源在 TRUSTED_PROXIES 内时，从 X-Forwarded-For 右侧往左跳过可信代理，
    取第一个不可信的地址；否则直接用 TCP 对端地址（客户端自己带的 X-Forwarded-For 不被采信）。"""
    peer = peer or ""
    if not forwarded_for or not _is_trusted(peer):
        return peer or "unknown"
    hops = [h.strip() for h in forwarded_for.split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted(hop):
            return hop[:64]
    return (hops[0] if hops else peer)[:64]


def client_ip(request) -> str:
    peer = request.client.host if getattr(request, "client", None) else None
    return client_ip_from(peer, request.headers.get("X-Forwarded-For"))


# ==================== API Token ====================

def hash_api_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_api_token() -> tuple[str, str, str]:
    """返回 (明文, prefix, sha256)。明文格式 cpt_<prefix>_<secret>，prefix 8 位小写字母数字。"""
    prefix = "".join(secrets.choice(_PREFIX_ALPHABET) for _ in range(8))
    secret = secrets.token_urlsafe(32)
    token = f"{API_TOKEN_PREFIX}{prefix}_{secret}"
    return token, prefix, hash_api_token(token)


def _parse_api_token(token: str) -> Optional[str]:
    if not token.startswith(API_TOKEN_PREFIX):
        return None
    parts = token.split("_", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        return None
    return parts[1]


def _authenticate_api_token(db: Session, token: str, ip: Optional[str]) -> Principal:
    from app.models import ApiToken, TeamMember, Team

    prefix = _parse_api_token(token)
    if not prefix:
        raise AuthError("invalid_token")
    row = db.query(ApiToken).filter(ApiToken.prefix == prefix).first()
    if row is None or not hmac.compare_digest(row.token_hash, hash_api_token(token)):
        raise AuthError("invalid_token")
    now = cn_now()
    if row.revoked_at is not None:
        raise AuthError("token_revoked", "API Token 已吊销")
    if row.expires_at is not None and row.expires_at <= now:
        raise AuthError("token_expired", "API Token 已过期")
    user = row.user
    if user is None or not user.is_enabled:
        raise AuthError("account_disabled", "账号不可用")
    if row.team_id is not None and not user.is_superuser:
        # 限定团队的 token：所有者被移出该团队（或团队已归档）后立即失效
        member = (
            db.query(TeamMember.id).join(Team, Team.id == TeamMember.team_id)
            .filter(TeamMember.team_id == row.team_id, TeamMember.user_id == user.id,
                    Team.archived_at.is_(None))
            .first()
        )
        if member is None:
            raise AuthError("token_team_revoked", "API Token 所属团队已不包含该用户")
    if row.last_used_at is None or now - row.last_used_at >= _LAST_USED_THROTTLE:
        row.last_used_at = now
        row.last_used_ip = (ip or "")[:64] or None
        try:
            db.commit()
        except Exception:
            db.rollback()
    return Principal(user, token=row, db=db)


# ==================== JWT ====================

def _authenticate_jwt(db: Session, token: str) -> Principal:
    from app.models import User

    payload = decode_access_token(token)
    if payload is None:
        raise AuthError("invalid_token")
    try:
        user_id = int(payload.get("sub"))
    except (TypeError, ValueError):
        raise AuthError("invalid_token")
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise AuthError("invalid_token")
    # ver 不一致：改过密码、登出、被禁用或被重置过密码，旧 token 一律作废
    if payload.get("ver") != (user.token_version or 0):
        raise AuthError("token_revoked", "登录已失效，请重新登录")
    if not user.is_enabled:
        raise AuthError("account_disabled", "账号不可用")
    return Principal(user, db=db)


def authenticate_token(db: Session, token: Optional[str], ip: Optional[str] = None) -> Principal:
    """REST / WebSocket / /metrics 共用的认证入口"""
    if not token:
        raise AuthError("not_authenticated", "Not authenticated")
    if token.startswith(API_TOKEN_PREFIX):
        return _authenticate_api_token(db, token, ip)
    return _authenticate_jwt(db, token)


def issue_access_token(user) -> str:
    from app.core.security import create_access_token
    return create_access_token({"sub": str(user.id), "ver": user.token_version or 0})


def revoke_user_sessions(user) -> None:
    """令该用户已签发的全部 JWT 失效（API Token 不受影响，需单独吊销）"""
    user.token_version = (user.token_version or 0) + 1

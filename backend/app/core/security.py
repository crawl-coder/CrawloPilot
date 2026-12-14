from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from jwt.exceptions import InvalidTokenError

from app.core.config import settings


PASSWORD_MIN_LENGTH = 8
# bcrypt 只使用前 72 字节，新版 bcrypt 对超长输入直接抛 ValueError（此前表现为 500）
PASSWORD_MAX_BYTES = 72


def password_policy_error(password: Optional[str]) -> Optional[str]:
    """密码策略校验：通过返回 None，否则返回可直接展示给用户的错误说明"""
    if password is None or len(password) < PASSWORD_MIN_LENGTH:
        return f"密码长度至少 {PASSWORD_MIN_LENGTH} 位"
    if len(password.encode("utf-8")) > PASSWORD_MAX_BYTES:
        return f"密码不能超过 {PASSWORD_MAX_BYTES} 字节（UTF-8 编码；一个汉字占 3 字节）"
    return None


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))
    except ValueError:
        # 超过 72 字节的输入或损坏的哈希：按校验失败处理，不抛 500
        return False


def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password.encode('utf-8'), salt)
    return hashed.decode('utf-8')


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """签发访问令牌。

    exp / iat 一律用带时区的 UTC 时间：JWT 规范里它们是 UTC 时间戳，
    用北京时间的 naive 值会被当成 UTC 处理，令牌实际有效期多出 8 小时。
    落库时间仍用 cn_now()，与这里无关。
    """
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta is None:
        expires_delta = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"iat": now, "exp": now + expires_delta})
    return jwt.encode(to_encode, settings.jwt_secret, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    """校验并解析访问令牌；签名错误、过期、格式错误一律返回 None。"""
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.ALGORITHM])
    except InvalidTokenError:
        return None

from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from jwt.exceptions import InvalidTokenError

from app.core.config import settings


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))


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

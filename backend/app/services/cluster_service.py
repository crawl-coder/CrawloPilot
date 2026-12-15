"""集群连接（ClusterConnection）与分布式运行的公共工具（V3 P4，计划 4.3 / 6.3）。

- Redis 连接地址只以 Fernet 密文落库（``cluster_connection.redis_url_enc``）；
- 运行的 ``settings`` 快照里只保存引用占位符 ``REDIS_URL=cluster:<connection_id>``，
  真正的地址在构建 run spec（Agent 领取）时按 ``run.cluster_connection_id`` 解密解析，
  因此数据库与运行接口都不会出现 Redis 明文 / 密码；
- PROJECT_NAME 按 Crawlo 规则：字母、数字、下划线、连字符（1..64 字符）。
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

from app.core.crypto import decrypt_text
from app.models import ClusterConnection, Project, Spider

CLUSTER_REDIS_REF_PREFIX = "cluster:"
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_INVALID_PROJECT_CHARS = re.compile(r"[^A-Za-z0-9_-]+")


class ClusterConfigError(ValueError):
    """集群连接缺失 / 不可用 / 地址非法（spec 构建失败时记为 env_error）"""


def validate_project_name(name) -> str:
    value = str(name or "").strip()
    if not value:
        raise ValueError("project_name 不能为空")
    if not PROJECT_NAME_RE.match(value):
        raise ValueError("project_name 只能包含字母、数字、下划线、连字符，长度 1-64")
    return value


def sanitize_project_name(value, fallback: Optional[str] = None) -> str:
    """把任意名称转换成合法的 Crawlo PROJECT_NAME（非法字符替换为下划线，截断 64）"""
    for raw in (value, fallback):
        if raw is None:
            continue
        cleaned = _INVALID_PROJECT_CHARS.sub("_", str(raw).strip()).strip("_")
        cleaned = cleaned[:64]
        if cleaned:
            return cleaned
    return "crawlo"


def default_project_name(project: Optional[Project], spider: Optional[Spider]) -> str:
    """默认 PROJECT_NAME：优先项目名，其次爬虫名，最后 project_<id>/crawlo；保证合法且稳定。"""
    project_name = project.name if project is not None else None
    spider_name = spider.name if spider is not None else None
    if project_name:
        return sanitize_project_name(project_name, spider_name)
    if spider_name:
        return sanitize_project_name(spider_name)
    if project is not None and project.id is not None:
        return f"project_{project.id}"
    return "crawlo"


def validate_redis_url(url) -> str:
    """校验 redis:// 或 rediss:// 地址，返回去首尾空白后的原值（保留密码，仅用于加密落库）"""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("redis_url 不能为空")
    value = url.strip()
    if any(ord(c) < 0x20 for c in value):
        raise ValueError("redis_url 不能包含控制字符")
    parsed = urlparse(value)
    if parsed.scheme not in ("redis", "rediss"):
        raise ValueError("redis_url 必须以 redis:// 或 rediss:// 开头")
    if not parsed.hostname:
        raise ValueError("redis_url 缺少主机名")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("redis_url 端口不合法")
    if port is not None and not (1 <= int(port) <= 65535):
        raise ValueError("redis_url 端口超出范围")
    if parsed.path not in ("", "/") and not re.match(r"^/\d+$", parsed.path or ""):
        raise ValueError("redis_url 的 db 必须是数字（如 /0）")
    return value


def parse_redis_endpoint(url: Optional[str]) -> dict:
    """从 Redis 地址提取用于展示的脱敏信息：host / port / has_password / tls。不返回密码或完整 URL。"""
    if not url:
        return {"host": None, "port": None, "has_password": False, "tls": False}
    try:
        parsed = urlparse(url)
        return {
            "host": parsed.hostname,
            "port": parsed.port or (6380 if parsed.scheme == "rediss" else 6379),
            "has_password": parsed.password is not None,
            "tls": parsed.scheme == "rediss",
        }
    except ValueError:
        return {"host": None, "port": None, "has_password": False, "tls": False}


def mask_redis_url(url: Optional[str]) -> str:
    """日志 / 提示用：隐藏 Redis 密码（保留 scheme、用户名、主机、端口、db）"""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if parsed.password is None and parsed.username is None:
            return url
        userinfo = parsed.username or ""
        if parsed.password is not None:
            userinfo = f"{userinfo}:***" if userinfo else ":***"
        hostport = parsed.hostname or ""
        if ":" in hostport:
            hostport = f"[{hostport}]"
        if parsed.port:
            hostport = f"{hostport}:{parsed.port}"
        rest = parsed.path or ""
        return f"{parsed.scheme}://{userinfo}@{hostport}{rest}"
    except ValueError:
        return "redis://***"


def redis_url_for_connection(connection: ClusterConnection) -> str:
    url = decrypt_text(connection.redis_url_enc)
    if not url:
        raise ClusterConfigError("集群连接地址解密失败（密钥可能已更换）")
    try:
        return validate_redis_url(url)
    except ValueError as e:
        raise ClusterConfigError(f"集群连接地址不合法: {e}")


def redis_url_for_run(db, run) -> str:
    """按运行的 cluster_connection_id（或 settings 引用占位符）解析 Redis 地址。"""
    conn_id = getattr(run, "cluster_connection_id", None)
    if conn_id is None and isinstance(getattr(run, "settings", None), dict):
        ref = str(run.settings.get("REDIS_URL") or "")
        if ref.startswith(CLUSTER_REDIS_REF_PREFIX):
            tail = ref[len(CLUSTER_REDIS_REF_PREFIX):]
            if tail.isdigit():
                conn_id = int(tail)
    if conn_id is None:
        raise ClusterConfigError("分布式运行缺少集群连接（cluster_connection_id）")
    conn = db.get(ClusterConnection, int(conn_id))
    if conn is None:
        raise ClusterConfigError("集群连接不存在或已被删除")
    if not conn.is_active:
        raise ClusterConfigError("集群连接已停用")
    return redis_url_for_connection(conn)

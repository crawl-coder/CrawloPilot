"""
统一时间工具

项目既有数据库时间统一使用中国时区（Asia/Shanghai, UTC+8）naive。
V3 P4 调度引擎新增的 next_fire_at / anchor_at 按计划 4.3 存储为 UTC naive，
两者之间用下面的 cn_to_utc_naive / utc_to_cn_naive 转换（Asia/Shanghai 无夏令时，固定 UTC+8）。
禁止再使用 datetime.utcnow()。
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


CN_TZ = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc


def cn_now() -> datetime:
    """返回当前中国时区时间（naive，落库即北京时间）"""
    return datetime.now(CN_TZ).replace(tzinfo=None)


def cn_now_aware() -> datetime:
    """返回带时区的当前中国时间（用于 APScheduler 等需要 aware datetime 的场景）"""
    return datetime.now(CN_TZ)


def utc_now() -> datetime:
    """返回当前 UTC 时间（naive，落库即 UTC；调度引擎 next_fire_at / anchor_at 使用）"""
    return datetime.now(UTC).replace(tzinfo=None)


def cn_to_utc_naive(dt: datetime) -> datetime:
    """北京时间 / 带时区时间 → UTC naive。naive 输入按 Asia/Shanghai 解释（仓库既有约定）。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return dt.astimezone(UTC).replace(tzinfo=None)


def utc_to_cn_naive(dt: datetime) -> datetime:
    """UTC naive（或带时区时间）→ 北京时间 naive（仓库其他 datetime 列的统一约定）。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(CN_TZ).replace(tzinfo=None)

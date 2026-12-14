"""
Crawlo 运行日志的指标解析与成败判定（C6 / C7 止血）

原先本地、SSH、Docker、Agent 各有一份正则，errors 永远是 0（格式对不上），
统计字典取第一处匹配，且只看退出码判断成败。这里合并为一份：

- pages / items：取 Crawlo 统计字典（``{spider} stats:`` 之后的 pprint 字典）里
  ``response_received_count`` / ``item_successful_count`` 的**最后一处**匹配
  （兼容 1.7 的 ``crawlo:`` 前缀）；没有统计字典时退回 ``Crawled X pages ... Y items``。
- errors：按 Crawlo 实际日志格式 ``... - [logger] - ERROR: ...`` 逐行计数，
  兼容旧的 ``[ERROR]``；只数 ERROR，不数 WARNING。
- reason：统计字典里的 ``'reason'``（Crawlo 的关闭原因，取最后一处）。
- 成败：退出码非 0 → 失败；退出码 0 但 reason 属于错误类（如 ``error``）→ 失败。

已知限制：统计字典以 INFO 级别打印，项目把 LOG_LEVEL 设为 WARNING 以上时读不到
（P0 不处理，P2 改为由 Agent 读取 Crawlo 的结构化统计）。

注意：``agent/crawlo_agent.py`` 内联了同样的逻辑（``parse_metrics`` / ``judge_result``），
改这里时同步改那里。
"""
import re
from dataclasses import dataclass
from typing import Optional, Tuple

_ITEMS_RE = re.compile(r"['\"](?:crawlo:)?item_successful_count['\"]\s*:\s*(\d+)")
_PAGES_RE = re.compile(r"['\"](?:crawlo:)?response_received_count['\"]\s*:\s*(\d+)")
_REASON_RE = re.compile(r"['\"]reason['\"]\s*:\s*['\"]([^'\"]*)['\"]")
_CRAWLED_RE = re.compile(
    r"(?:Crawled|crawled|已爬取)\s+(\d+)\s+(?:pages?|页).*?(\d+)\s+(?:items?|条)",
    re.IGNORECASE,
)
# Crawlo 格式："2026-01-01 00:00:00,000 - [RuntimeEngine] - ERROR: ..."；旧格式 "[ERROR]"
_ERROR_LINE_RE = re.compile(r"(?:\s-\sERROR:|\[ERROR\])")

# 视为失败的关闭原因（shutdown 是收到 SIGTERM 的正常关闭，不算失败）
ERROR_REASONS = frozenset({"error"})


@dataclass
class CrawlMetrics:
    pages: int = 0
    items: int = 0
    errors: int = 0
    reason: Optional[str] = None

    def as_tuple(self) -> Tuple[int, int, int]:
        return self.pages, self.items, self.errors


def _last_int(pattern: re.Pattern, text: str) -> Optional[int]:
    last = None
    for m in pattern.finditer(text):
        last = m
    return int(last.group(1)) if last else None


def parse_metrics(text: Optional[str]) -> CrawlMetrics:
    """从日志文本解析指标"""
    m = CrawlMetrics()
    if not text:
        return m

    items = _last_int(_ITEMS_RE, text)
    pages = _last_int(_PAGES_RE, text)
    if items is None or pages is None:
        last_crawled = None
        for mm in _CRAWLED_RE.finditer(text):
            last_crawled = mm
        if last_crawled:
            if pages is None:
                pages = int(last_crawled.group(1))
            if items is None:
                items = int(last_crawled.group(2))
    m.items = items or 0
    m.pages = pages or 0

    m.errors = sum(1 for line in text.splitlines() if _ERROR_LINE_RE.search(line))

    last_reason = None
    for mm in _REASON_RE.finditer(text):
        last_reason = mm
    m.reason = last_reason.group(1) if last_reason else None
    return m


def is_error_reason(reason: Optional[str]) -> bool:
    return bool(reason) and reason.strip().lower() in ERROR_REASONS


def judge_result(exit_code: Optional[int], metrics: CrawlMetrics) -> Tuple[bool, Optional[str]]:
    """返回 (是否成功, 失败原因)"""
    if exit_code is None:
        return False, "进程退出码未知"
    if exit_code != 0:
        return False, f"进程退出码: {exit_code}"
    if is_error_reason(metrics.reason):
        return False, f"Crawlo 关闭原因为 {metrics.reason}（退出码 0），按失败处理"
    return True, None

"""
任务日志文件读取（R1 止血）

- 日志统一落在 ``{UPLOAD_DIR}/_task_logs/task_{id}.log``（本地执行器由 stdout 读线程实时写入，
  Agent 上报追加写入，Docker / SSH 结束时落盘）。
- 读末尾 N 行时从文件尾部按块倒读，不把整个文件读进内存。
- level / since 过滤在取末尾 N 行**之前**做（先过滤、再取最后 N 条匹配行）。
"""
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from app.core.config import settings
from app.core.time_utils import cn_now

LOGS_DIR = Path(settings.UPLOAD_DIR) / "_task_logs"

LinePredicate = Callable[[str], bool]


def task_log_path(task_id) -> Path:
    return LOGS_DIR / f"task_{task_id}.log"


def read_tail_lines(
    path,
    tail: int = 100,
    predicate: Optional[LinePredicate] = None,
    block_size: int = 64 * 1024,
) -> List[str]:
    """从文件尾部倒读，返回最后 ``tail`` 条（满足 predicate 的）行，不含换行符。"""
    if tail <= 0:
        return []
    try:
        f = open(path, "rb")
    except OSError:
        return []
    found: List[str] = []
    with f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        remainder = b""
        first_block = True
        while pos > 0 and len(found) < tail:
            step = min(block_size, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step) + remainder
            parts = chunk.split(b"\n")
            # parts[0] 可能是被块边界截断的半行，留到下一轮拼接
            remainder = parts[0] if pos > 0 else b""
            complete = parts[1:] if pos > 0 else parts
            if first_block and complete and complete[-1] == b"":
                complete = complete[:-1]  # 文件以换行结尾
            first_block = False
            for raw in reversed(complete):
                line = raw.decode("utf-8", errors="replace").rstrip("\r")
                if predicate is None or predicate(line):
                    found.append(line)
                    if len(found) >= tail:
                        break
    found.reverse()
    return found


def _extract_log_ts(line: str) -> Optional[datetime]:
    """从行首解析时间戳：``YYYY-MM-DD HH:MM:SS`` 或 ``HH:MM:SS``（按今天）"""
    if not line:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    m2 = re.match(r"^(\d{2}:\d{2}:\d{2})", line)
    if m2:
        try:
            return datetime.combine(cn_now().date(), datetime.strptime(m2.group(1), "%H:%M:%S").time())
        except ValueError:
            return None
    return None


def make_line_filter(level: Optional[str] = None, since: Optional[str] = None) -> Optional[LinePredicate]:
    """构造按级别关键词 / 时间窗口过滤的行谓词；都不传时返回 None（不过滤）。

    - level：ERROR（含 Traceback）/ WARN / INFO，大小写不敏感；其他值不过滤
    - since：``30s`` / ``30m`` / ``1h`` / ``1d``；没有时间戳的行（如堆栈续行）保留
    """
    checks: List[LinePredicate] = []
    kw = (level or "").strip().upper()
    if kw == "ERROR":
        checks.append(lambda ln: "ERROR" in ln.upper() or "Traceback" in ln)
    elif kw in ("WARN", "WARNING"):
        checks.append(lambda ln: "WARN" in ln.upper())
    elif kw == "INFO":
        checks.append(lambda ln: "INFO" in ln.upper())

    if since:
        m = re.fullmatch(r"(\d+)([smhd])", since.strip())
        if m:
            seconds = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
            cutoff = cn_now() - timedelta(seconds=seconds)

            def _since_ok(ln: str) -> bool:
                ts = _extract_log_ts(ln)
                return ts is None or ts >= cutoff
            checks.append(_since_ok)

    if not checks:
        return None
    return lambda ln: all(c(ln) for c in checks)


def tail_text(text: str, tail: int, predicate: Optional[LinePredicate] = None) -> List[str]:
    """对已在内存中的日志文本做同样的"先过滤、再取末尾 N 行"。"""
    if not text:
        return []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if predicate is not None:
        lines = [ln for ln in lines if predicate(ln)]
    return lines[-tail:] if tail > 0 else []


# ==================== V3 P2：走 LogStore 读取（新路径 + 旧路径只读兼容） ====================

def read_run_tail(run_id, tail: int = 100, predicate: Optional[LinePredicate] = None,
                  created_at=None, max_scan: int = 50000) -> List[str]:
    """从 LogStore 倒读：返回最后 ``tail`` 条满足 predicate 的行（过滤先于截取）。"""
    from app.services.log_query import query_logs
    from app.services.log_store import get_log_store

    if tail <= 0:
        return []
    store = get_log_store()
    found: List[str] = []
    offset = None
    scanned = 0
    while len(found) < tail and scanned < max_scan:
        page = query_logs(store, int(run_id), created_at=created_at, offset=offset, direction="backward",
                          limit=max(tail, 200), final=True)
        lines = page["lines"]
        if not lines:
            break
        scanned += len(lines)
        for ln in reversed(lines):
            text = ln["text"]
            if predicate is None or predicate(text):
                found.append(text)
                if len(found) >= tail:
                    break
        if page["bof"]:
            break
        offset = page["start_offset"]
    found.reverse()
    return found


def read_run_lines(run_id, limit: int = 2000, created_at=None) -> List[str]:
    """取运行时日志的最后 limit 行（旧执行器运行的指标解析用）"""
    return read_run_tail(run_id, limit, None, created_at)

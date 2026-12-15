"""
运行日志查询（V3 计划 5.6 / 6.3）：在 LogStore 之上做服务端流式扫描。

- 行解析：Crawlo 默认格式 ``2026-01-01 00:00:00,123 - [logger] - LEVEL: msg``（也认 ``- LEVEL - path:lineno:``
  与旧的 ``[LEVEL]``）。没有级别的行（Traceback、pprint 的统计字典续行）继承上一条带级别行的级别与时间戳。
- 过滤（级别下限 + 关键词，不区分大小写）先于截取：向前读收集 ``limit`` 条**匹配**行；倒读同理。
- 游标：单 worker 时是整数字节 offset（行首）；合并视图是 ``w0:123,w1:456``（每个 worker 的 offset）。
  向前读返回 ``next_offset``（继续往后读的起点）；倒读 / 从尾部读返回 ``start_offset``（继续往前翻的终点）。
  每行的 ``offset`` 也是可用的倒读游标（读取该行之前的内容）。
- 单次请求最多扫描 ``MAX_SCAN_BYTES``，过滤条件很严时可能返回少于 limit 行但游标已前进（eof/bof 为假），
  客户端继续翻页即可。
- 合并视图：各 worker 各读一页后按行首时间戳归并；只输出不晚于（倒读：不早于）各未读完 worker 已读到的
  最后时间戳的行，保证翻页之间不丢不重、顺序尽量正确。
"""
from __future__ import annotations

import heapq
import re
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from app.services.log_store import LocalLogStore, valid_worker
from app.services.run_params import mask_text

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "WARN": 30, "ERROR": 40, "CRITICAL": 50, "FATAL": 50}
_LEVEL_RE = re.compile(r" - (DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)(?::| - )|\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\]")
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:[.,](\d{1,6}))?")
MAX_SCAN_BYTES = 16 * 1024 * 1024
MAX_PENDING_LINES = 5000   # 倒读时等待"所属带级别行"的续行上限，超过按无级别处理
BLOCK = 64 * 1024
MAX_LIMIT = 2000


def normalize_level(level: Optional[str]) -> Optional[str]:
    if not level:
        return None
    lv = level.strip().upper()
    if lv == "WARN":
        lv = "WARNING"
    if lv == "FATAL":
        lv = "CRITICAL"
    if lv not in LEVELS:
        raise ValueError(f"未知的日志级别：{level}")
    return lv


def parse_head(text: str) -> Tuple[Optional[str], Optional[str]]:
    """(level, ts)；ts 为可排序字符串 ``YYYY-MM-DD HH:MM:SS.ffffff``"""
    ts = None
    m = _TS_RE.match(text)
    if m:
        ts = f"{m.group(1)} {m.group(2)}.{(m.group(3) or '').ljust(6, '0')}"
    level = None
    lm = _LEVEL_RE.search(text, 0, 200) if (m or text.startswith("[")) else None
    if lm:
        level = normalize_level(lm.group(1) or lm.group(2))
    return level, ts


@dataclass
class Line:
    text: str
    offset: int          # 行首字节 offset
    end: int             # 下一行行首
    level: Optional[str] = None
    ts: Optional[str] = None
    worker: Optional[str] = None
    headed: bool = False
    cursor: Optional[object] = None  # 合并视图里该行的倒读游标

    def as_dict(self) -> dict:
        return {"text": self.text, "level": self.level, "offset": self.cursor if self.cursor is not None else self.offset,
                "worker": self.worker, "ts": self.ts}


Predicate = Callable[[Line], bool]


def make_predicate(level: Optional[str] = None, q: Optional[str] = None) -> Optional[Predicate]:
    lv = normalize_level(level)
    needle = (q or "").strip().lower()
    if not lv and not needle:
        return None
    floor = LEVELS[lv] if lv else None

    def pred(line: Line) -> bool:
        if floor is not None and (line.level is None or LEVELS[line.level] < floor):
            return False
        if needle and needle not in line.text.lower():
            return False
        return True
    return pred


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").rstrip("\r")


def _make_line(raw: bytes, start: int, end: int, worker: str) -> Line:
    text = _decode(raw)
    level, ts = parse_head(text)
    return Line(text=text, offset=start, end=end, level=level, ts=ts, worker=worker, headed=level is not None)


# ==================== 单 worker ====================

@dataclass
class Page:
    lines: List[Line]
    start: int            # 第一条返回行（或扫描起点）的 offset：倒读游标
    next: int             # 继续向后读的 offset
    bof: bool
    eof: bool
    size: int
    scanned_all: bool = True  # 合并视图用：是否已把该方向可读的匹配行收齐（无剩余匹配行）
    meta: Dict = field(default_factory=dict)


class WorkerReader:
    def __init__(self, store: LocalLogStore, run_id: int, worker: str, created_at=None):
        self.store, self.run_id, self.worker, self.created_at = store, run_id, valid_worker(worker), created_at
        self.is_gz = store.is_gzip(run_id, self.worker, created_at=created_at)
        self.size = store.size(run_id, self.worker, created_at=created_at)

    def _stream(self, offset: int, end: Optional[int] = None) -> Iterator[bytes]:
        return self.store.open_stream(self.run_id, self.worker, offset, end=end, created_at=self.created_at)

    def iter_lines(self, offset: int = 0, final: bool = True, end: Optional[int] = None) -> Iterator[Line]:
        """从 offset 起逐行（offset 须在行首）。final=False 时不返回末尾没有换行的半行。"""
        pos = offset
        buf = b""
        stop = end if end is not None else None
        for chunk in self._stream(offset, stop):
            buf += chunk
            while True:
                i = buf.find(b"\n")
                if i < 0:
                    break
                raw, buf = buf[:i], buf[i + 1:]
                yield _make_line(raw, pos, pos + i + 1, self.worker)
                pos += i + 1
        if buf and final:
            yield _make_line(buf, pos, pos + len(buf), self.worker)

    def context_before(self, offset: int) -> Tuple[Optional[str], Optional[str]]:
        """offset 之前最近一条带级别行的 (level, ts)，用于从中间开始向前读时给续行定级。最多回看 64 KiB。"""
        if offset <= 0:
            return None, None
        start = max(0, offset - BLOCK)
        data = self.store.read_block(self.run_id, self.worker, start, offset, created_at=self.created_at)
        parts = data.split(b"\n")
        if start > 0:
            parts = parts[1:]
        for raw in reversed(parts):
            level, ts = parse_head(_decode(raw))
            if level is not None:
                return level, ts
        return None, None

    # ---------- 向前读 ----------
    def forward(self, offset: int, limit: int, pred: Optional[Predicate], final: bool,
                max_scan: int = MAX_SCAN_BYTES) -> Page:
        offset = max(0, min(int(offset), self.size))
        level, ts = self.context_before(offset)
        lines: List[Line] = []
        pos = offset
        reached_end = True
        for line in self.iter_lines(offset, final=final):
            if line.headed:
                level, ts = line.level, line.ts
            else:
                line.level = level
                line.ts = line.ts or ts
            if pred is None or pred(line):
                if len(lines) >= limit:
                    reached_end = False
                    break
                lines.append(line)
            pos = line.end
            if pos - offset >= max_scan and len(lines) < limit:
                reached_end = False
                break
        eof = reached_end and pos >= self.size if final else reached_end
        page = Page(lines, offset, pos, offset <= 0, eof, self.size)
        page.scanned_all = reached_end
        return page

    # ---------- 倒读 ----------
    def _complete_end(self, end: int, final: bool) -> int:
        """非终态时排除末尾半行：返回最后一个换行之后的位置"""
        if final or end <= 0:
            return end
        start = end
        while start > 0:
            s = max(0, start - BLOCK)
            data = self.store.read_block(self.run_id, self.worker, s, start, created_at=self.created_at)
            i = data.rfind(b"\n")
            if i >= 0:
                return s + i + 1
            start = s
        return 0

    def _reverse_lines(self, end: int) -> Iterator[Line]:
        """从 end（行首或文件末尾）倒序逐行"""
        pos = end
        tail = b""   # 上一块开头那段：属于一条从更早位置开始的行的后半部分
        first = True
        while pos > 0:
            s = max(0, pos - BLOCK)
            data = self.store.read_block(self.run_id, self.worker, s, pos, created_at=self.created_at) + tail
            parts = data.split(b"\n")
            if first:
                first = False
                if parts and parts[-1] == b"":
                    parts.pop()  # 以换行结尾：最后的空串不是一行
                    trailing = False
                else:
                    trailing = True  # 末尾半行（无换行）
            else:
                trailing = False
            if s > 0:
                tail = parts[0]
                parts = parts[1:]
                base = s + len(tail) + 1
            else:
                tail = b""
                base = 0
            starts = []
            p = base
            for raw in parts:
                starts.append(p)
                p += len(raw) + 1
            for idx in range(len(parts) - 1, -1, -1):
                raw = parts[idx]
                start = starts[idx]
                line_end = start + len(raw) + (0 if (trailing and idx == len(parts) - 1) else 1)
                yield _make_line(raw, start, line_end, self.worker)
            trailing = False
            pos = s

    def backward(self, end: Optional[int], limit: int, pred: Optional[Predicate], final: bool,
                 max_scan: int = MAX_SCAN_BYTES) -> Page:
        if end is None:
            end = self._complete_end(self.size, final)
            nxt = end
        else:
            end = max(0, min(int(end), self.size))
            nxt = end
        if self.is_gz:
            return self._backward_by_forward(end, nxt, limit, pred)
        found: List[Line] = []      # 新 → 旧
        pending: List[Line] = []    # 尚未找到所属带级别行的续行（新 → 旧）
        earliest = end              # 已判定行中最早的 offset
        full = False
        scanned = 0

        def evaluate(group: List[Line]) -> bool:
            nonlocal earliest
            for ln in group:
                if pred is None or pred(ln):
                    if len(found) >= limit:
                        return True
                    found.append(ln)
                earliest = ln.offset
            return False

        stopped = False
        for line in self._reverse_lines(end):
            scanned += line.end - line.offset
            if line.headed:
                for p in pending:
                    p.level = line.level
                    p.ts = p.ts or line.ts
                group = pending + [line]
                pending = []
                if evaluate(group):
                    full = True
                    break
            else:
                pending.append(line)
                if len(pending) > MAX_PENDING_LINES:
                    if evaluate(pending):
                        full = True
                        break
                    pending = []
            if scanned >= max_scan and not pending:
                stopped = True
                break
        else:
            if pending and evaluate(pending):
                full = True
        bof = not full and not stopped and earliest <= 0
        found.reverse()
        start = found[0].offset if (found and full) else earliest
        if full and found:
            start = found[0].offset
        page = Page(found, start, nxt, bof, nxt >= self.size if final else False, self.size)
        page.scanned_all = bof
        return page

    def _backward_by_forward(self, end: int, nxt: int, limit: int, pred: Optional[Predicate]) -> Page:
        """gzip 文件不能高效倒读：从头向前扫到 end，保留最后 limit 条匹配行"""
        window: deque = deque(maxlen=limit)
        level = ts = None
        total = 0
        for line in self.iter_lines(0, final=True, end=end):
            if line.headed:
                level, ts = line.level, line.ts
            else:
                line.level, line.ts = level, line.ts or ts
            if pred is None or pred(line):
                window.append(line)
                total += 1
        found = list(window)
        bof = total <= limit
        start = found[0].offset if (found and not bof) else 0
        page = Page(found, start, nxt, bof, nxt >= self.size, self.size)
        page.scanned_all = bof
        return page


# ==================== 游标 ====================

def encode_cursor(pos: Dict[str, int]) -> str:
    return ",".join(f"{w}:{int(o)}" for w, o in pos.items())


def decode_cursor(value, workers: List[str]) -> Optional[Dict[str, int]]:
    """合并视图游标；整数（单 worker 游标）对所有 worker 不适用时视为无效 → None"""
    if value is None or value == "":
        return None
    out: Dict[str, int] = {}
    for part in str(value).split(","):
        if ":" not in part:
            raise ValueError("游标格式错误")
        w, o = part.rsplit(":", 1)
        out[valid_worker(w)] = max(0, int(o))
    return {w: out.get(w, 0) for w in workers} if workers else out


def _ts_key(line: Line):
    return line.ts or ""


# ==================== 查询入口 ====================

def _apply_mask(lines: List[Line], values: Optional[List[str]]) -> List[Line]:
    if values:
        for ln in lines:
            ln.text = mask_text(ln.text, values)
    return lines


def query_logs(store: LocalLogStore, run_id: int, *, created_at=None, worker: Optional[str] = None,
               offset=None, direction: Optional[str] = None, limit: int = 200, level: Optional[str] = None,
               q: Optional[str] = None, final: bool = True, workers: Optional[List[str]] = None,
               mask_values: Optional[List[str]] = None) -> dict:
    limit = max(1, min(int(limit or 200), MAX_LIMIT))
    pred = make_predicate(level, q)
    all_workers = workers if workers is not None else store.workers(run_id, created_at=created_at)
    if direction not in (None, "forward", "backward"):
        raise ValueError("direction 只能是 forward / backward")
    if worker in (None, "") and len(all_workers) <= 1:
        worker = all_workers[0] if all_workers else "w0"
    if worker in (None, "", "all", "*"):
        return _query_merged(store, run_id, created_at, all_workers, offset, direction, limit, pred, final,
                             mask_values=mask_values)
    worker = valid_worker(worker)
    reader = WorkerReader(store, run_id, worker, created_at)
    if offset in (None, ""):
        page = reader.backward(None, limit, pred, final)
    else:
        try:
            off = int(offset)
        except (TypeError, ValueError):
            raise ValueError("offset 必须是整数（单 worker）")
        if (direction or "forward") == "forward":
            page = reader.forward(off, limit, pred, final)
        else:
            page = reader.backward(off, limit, pred, final)
    _apply_mask(page.lines, mask_values)
    return {
        "run_id": run_id, "worker": worker, "workers": all_workers or [worker],
        "lines": [ln.as_dict() for ln in page.lines],
        "start_offset": page.start, "next_offset": page.next, "bof": page.bof, "eof": page.eof,
        "size": page.size, "truncated": store.is_truncated(run_id, worker, created_at=created_at), "final": final,
    }


def _query_merged(store, run_id, created_at, workers, offset, direction, limit, pred, final,
                  mask_values: Optional[List[str]] = None) -> dict:
    readers = {w: WorkerReader(store, run_id, w, created_at) for w in workers}
    cursor = decode_cursor(offset, workers) if offset not in (None, "") else None
    backward = cursor is None or (direction or "forward") == "backward"
    pages: Dict[str, Page] = {}
    for w, r in readers.items():
        if backward:
            pages[w] = r.backward(None if cursor is None else cursor[w], limit, pred, final)
        else:
            pages[w] = r.forward(cursor[w], limit, pred, final)
    merged = sorted(((ln for p in pages.values() for ln in p.lines)),
                    key=lambda ln: (_ts_key(ln), workers.index(ln.worker), ln.offset))
    if backward:
        # 只输出不早于各"还有更早匹配行"的 worker 已读到的最早时间戳
        bounds = [p.lines[0].ts for p in pages.values() if not p.scanned_all and p.lines and p.lines[0].ts]
        if bounds:
            cut = max(bounds)
            kept = [ln for ln in merged if (ln.ts or "") >= cut]
            merged = kept or merged[-1:]
        merged = merged[-limit:]
    else:
        bounds = [p.lines[-1].ts for p in pages.values() if not p.scanned_all and p.lines and p.lines[-1].ts]
        if bounds:
            cut = min(bounds)
            kept = [ln for ln in merged if (ln.ts or "") <= cut]
            merged = kept or merged[:1]
        merged = merged[:limit]
    emitted: Dict[str, List[Line]] = {w: [] for w in workers}
    for ln in merged:
        emitted[ln.worker].append(ln)
    # 每个 worker 本页的上界（向后读的起点）
    upper: Dict[str, int] = {}
    lower: Dict[str, int] = {}
    for w, p in pages.items():
        em = emitted[w]
        if backward:
            upper[w] = p.next
            if em and len(em) == len(p.lines):
                lower[w] = p.start
            elif em:
                lower[w] = em[0].offset      # 该 worker 更早的行下一轮从 start 重读（end 不含 start 本身）
            else:
                lower[w] = p.start           # 读了但一条没发出去：下一轮从这里重读
        else:
            lower[w] = p.start
            if em and len(em) < len(p.lines):
                upper[w] = em[-1].end
            elif em or not p.lines:
                upper[w] = p.next
            else:
                upper[w] = p.start
    # 每行的倒读游标：各 worker 取"该行及之后第一条本 worker 行"的 offset，没有则取本页上界
    bound = dict(upper)
    for ln in reversed(merged):
        bound[ln.worker] = ln.offset
        ln.cursor = encode_cursor(bound)
    _apply_mask(merged, mask_values)
    return {
        "run_id": run_id, "worker": "all", "workers": workers,
        "lines": [ln.as_dict() for ln in merged],
        "start_offset": encode_cursor(lower), "next_offset": encode_cursor(upper),
        "bof": all(p.bof for p in pages.values()) and all(len(emitted[w]) == len(pages[w].lines) for w in workers),
        "eof": all(p.eof for p in pages.values()) and all(len(emitted[w]) == len(pages[w].lines) for w in workers),
        "size": sum(r.size for r in readers.values()),
        "truncated": any(store.is_truncated(run_id, w, created_at=created_at) for w in workers),
        "final": final,
    }


# ==================== 跟读（SSE） ====================

def follow(store: LocalLogStore, run_id: int, positions: Dict[str, int], *, created_at=None, final: bool = False,
           max_lines: int = 1000) -> List[Tuple[str, List[Line], int]]:
    """从 positions 跟读各 worker 新增的完整行，返回 [(worker, lines, next_offset)]（只含有新行的 worker）"""
    out = []
    for w in list(positions):
        r = WorkerReader(store, run_id, w, created_at)
        if r.size <= positions[w]:
            continue
        page = r.forward(positions[w], max_lines, None, final)
        if page.next != positions[w]:
            out.append((w, page.lines, page.next))
            positions[w] = page.next
    return out


# ==================== 下载 ====================

def iter_merged_text(store: LocalLogStore, run_id: int, workers: List[str], created_at=None,
                     mask_values: Optional[List[str]] = None) -> Iterator[bytes]:
    """多 worker 按行首时间戳多路归并，行前加 ``[worker] `` 标签"""
    def keyed(w):
        ts = ""
        for ln in WorkerReader(store, run_id, w, created_at).iter_lines(0, final=True):
            if ln.ts:
                ts = ln.ts
            yield (ts, workers.index(w), ln.offset, ln)
    for _ts, _i, _o, ln in heapq.merge(*(keyed(w) for w in workers)):
        yield f"[{ln.worker}] {mask_text(ln.text, mask_values)}\n".encode("utf-8")


def gzip_stream(chunks: Iterable[bytes], level: int = 6) -> Iterator[bytes]:
    comp = zlib.compressobj(level, zlib.DEFLATED, 31)
    buf = []
    size = 0
    for chunk in chunks:
        out = comp.compress(chunk)
        if out:
            buf.append(out)
            size += len(out)
        if size >= BLOCK:
            yield b"".join(buf)
            buf, size = [], 0
    buf.append(comp.flush())
    yield b"".join(buf)


def download_stream(store: LocalLogStore, run_id: int, worker: Optional[str], created_at=None,
                    mask_values: Optional[List[str]] = None) -> Tuple[Iterator[bytes], str]:
    """(gzip 字节流, 文件名)。mask_values 非空时逐行读取并掩码后再压缩。"""
    workers = store.workers(run_id, created_at=created_at)
    if worker in (None, "") and len(workers) <= 1:
        worker = workers[0] if workers else "w0"
    if worker in (None, "", "all", "*"):
        return gzip_stream(iter_merged_text(store, run_id, workers, created_at,
                                            mask_values=mask_values)), f"run_{run_id}.log.gz"
    worker = valid_worker(worker)
    name = f"run_{run_id}.log.gz" if len(workers) <= 1 else f"run_{run_id}_{worker}.log.gz"
    if mask_values:
        def masked_lines():
            for ln in WorkerReader(store, run_id, worker, created_at).iter_lines(0, final=True):
                yield f"{mask_text(ln.text, mask_values)}\n".encode("utf-8")
        return gzip_stream(masked_lines()), name
    path, is_gz = store.locate(run_id, worker, created_at=created_at)
    if path is not None and is_gz:
        def raw():
            with open(path, "rb") as f:
                while True:
                    b = f.read(BLOCK)
                    if not b:
                        return
                    yield b
        return raw(), name
    return gzip_stream(store.open_stream(run_id, worker, 0, created_at=created_at)), name

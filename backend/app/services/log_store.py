"""
运行日志存储（V3 计划 5.6）

``LogStore`` 抽象 + 本地文件实现 ``LocalLogStore``：

- 路径：``{RUN_LOG_DIR}/{yyyymm}/run_{id}/{worker}.log``（``RUN_LOG_DIR`` 默认 ``{UPLOAD_DIR}/logs``，
  ``yyyymm`` 取运行的 created_at）。旧路径 ``{UPLOAD_DIR}/_task_logs/task_{id}.log`` 只读兼容：
  新路径下没有任何文件时，把它当作 worker ``w0`` 的日志（旧执行器仍往旧路径写）。
- ``append(run_id, worker, offset, data)``：按字节 offset 幂等追加（重叠部分跳过、空洞报
  ``LogOffsetError``），单运行（所有 worker 合计）上限 ``AGENT_RUN_LOG_MAX_BYTES``，超出部分丢弃，
  每个 worker 第一次丢弃时写一次截断标记；逻辑 offset（含丢弃部分）照常前进，记在 ``{worker}.meta.json``。
- ``read`` / ``open_stream`` / ``size``：偏移量一律是**未压缩**字节；终态后可选压缩为 ``{worker}.log.gz``
  （``compress``），读取透明解压。压缩后再收到追加会先解压回普通文件。
- 多进程 / 多副本：跨进程的串行与幂等由调用方保证——Agent v1 的 ``append_logs`` 在事务里锁住
  run_worker 行、以库中 ``log_bytes`` 作为 ``received`` 传进来，写完再用带条件的 UPDATE 推进 offset。
  传了 ``received`` 时，文件（未截断状态）比它长的部分视为上次"写成功、提交失败"的残留，先截掉再追加，
  所以重试最终一致。进程内另用固定数量的分段锁（按 run/worker 取模，不随运行数增长）串行追加与压缩。
"""
from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from app.core.config import settings
from app.core.time_utils import cn_now

WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_WORKER = "w0"
TRUNCATED_MARKER = "\n[CrawloPilot] 日志超过单任务上限 {limit} 字节，之后的内容已丢弃\n"
_MONTH_RE = re.compile(r"^\d{6}$")
_LOCK_STRIPES = 64


class LogOffsetError(Exception):
    """offset 超过已接收的字节数（空洞）"""

    def __init__(self, expected: int):
        super().__init__(f"offset 超过已接收的 {expected} 字节")
        self.expected = expected


@dataclass
class AppendResult:
    next_offset: int     # 逻辑 offset（含截断后丢弃的部分）
    truncated: bool
    written: int         # 本次实际写入文件的字节数（不含截断标记）


def valid_worker(worker: Optional[str]) -> str:
    worker = worker or DEFAULT_WORKER
    if not WORKER_RE.match(worker):
        raise ValueError(f"非法的 worker 名称：{worker!r}")
    return worker


class LogStore:
    """日志存储接口（计划 5.6）。偏移量都是未压缩字节。"""

    def append(self, run_id: int, worker: str, offset: int, data: bytes, *,
               received: Optional[int] = None, created_at: Optional[datetime] = None) -> AppendResult:
        raise NotImplementedError

    def read(self, run_id: int, worker: str, offset: int = 0, limit: int = 64 * 1024, *,
             created_at: Optional[datetime] = None) -> bytes:
        raise NotImplementedError

    def size(self, run_id: int, worker: str, *, created_at: Optional[datetime] = None) -> int:
        raise NotImplementedError

    def open_stream(self, run_id: int, worker: str, offset: int = 0, *, chunk_size: int = 64 * 1024,
                    created_at: Optional[datetime] = None) -> Iterator[bytes]:
        raise NotImplementedError

    def workers(self, run_id: int, *, created_at: Optional[datetime] = None) -> List[str]:
        raise NotImplementedError


class LocalLogStore(LogStore):
    def __init__(self, root: Optional[Path] = None, legacy_dir: Optional[Path] = None):
        self._root = Path(root) if root else None
        self._legacy = Path(legacy_dir) if legacy_dir else None
        # 固定数量的分段锁：进程内串行同一 run/worker 的追加与压缩；不按运行建锁，内存不随运行数增长
        self._locks: Tuple[threading.Lock, ...] = tuple(threading.Lock() for _ in range(_LOCK_STRIPES))

    # ---------- 路径 ----------
    @property
    def root(self) -> Path:
        if self._root is not None:
            return self._root
        return Path(settings.RUN_LOG_DIR) if settings.RUN_LOG_DIR else Path(settings.UPLOAD_DIR) / "logs"

    @property
    def legacy_dir(self) -> Path:
        return self._legacy if self._legacy is not None else Path(settings.UPLOAD_DIR) / "_task_logs"

    def legacy_path(self, run_id: int) -> Path:
        return self.legacy_dir / f"task_{int(run_id)}.log"

    def run_dir(self, run_id: int, created_at: Optional[datetime] = None) -> Path:
        """运行的日志目录。给了 created_at 直接按月份定位；否则查找已有目录，都没有则用当前月份。"""
        name = f"run_{int(run_id)}"
        if created_at is not None:
            return self.root / created_at.strftime("%Y%m") / name
        root = self.root
        if root.is_dir():
            for month in sorted((p.name for p in root.iterdir() if _MONTH_RE.match(p.name)), reverse=True):
                cand = root / month / name
                if cand.is_dir():
                    return cand
        return root / cn_now().strftime("%Y%m") / name

    def relative_path(self, run_id: int, worker: str, created_at: Optional[datetime] = None) -> str:
        """写入 run_worker.log_path 的相对路径（相对 RUN_LOG_DIR）"""
        p = self.run_dir(run_id, created_at) / f"{valid_worker(worker)}.log"
        try:
            return str(p.relative_to(self.root))
        except ValueError:  # pragma: no cover
            return str(p)

    def _plain(self, run_id, worker, created_at=None) -> Path:
        return self.run_dir(run_id, created_at) / f"{valid_worker(worker)}.log"

    def _meta_path(self, plain: Path) -> Path:
        return plain.with_name(plain.stem + ".meta.json")

    def locate(self, run_id: int, worker: str, *, created_at: Optional[datetime] = None
               ) -> Tuple[Optional[Path], bool]:
        """(文件路径, 是否 gzip)；不存在时 (None, False)。新路径没有任何文件时回退到旧路径（只作 w0）。"""
        worker = valid_worker(worker)
        plain = self._plain(run_id, worker, created_at)
        if plain.exists():
            return plain, False
        gz = plain.with_name(plain.name + ".gz")
        if gz.exists():
            return gz, True
        if worker == DEFAULT_WORKER and not self._has_new_files(run_id, created_at):
            legacy = self.legacy_path(run_id)
            if legacy.exists():
                return legacy, False
        return None, False

    def path(self, run_id: int, worker: str = DEFAULT_WORKER, *, created_at: Optional[datetime] = None
             ) -> Optional[Path]:
        return self.locate(run_id, worker, created_at=created_at)[0]

    def _has_new_files(self, run_id, created_at=None) -> bool:
        d = self.run_dir(run_id, created_at)
        return d.is_dir() and any(_worker_of(p.name) for p in d.iterdir())

    def workers(self, run_id: int, *, created_at: Optional[datetime] = None) -> List[str]:
        d = self.run_dir(run_id, created_at)
        names = set()
        if d.is_dir():
            for p in d.iterdir():
                w = _worker_of(p.name)
                if w:
                    names.add(w)
        if not names and self.legacy_path(run_id).exists():
            names.add(DEFAULT_WORKER)
        return sorted(names, key=_worker_sort_key)

    # ---------- 元数据 ----------
    def _load_meta(self, plain: Path) -> dict:
        try:
            return json.loads(self._meta_path(plain).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_meta(self, plain: Path, meta: dict) -> None:
        mp = self._meta_path(plain)
        tmp = mp.with_name(mp.name + ".tmp")
        tmp.write_text(json.dumps(meta), encoding="utf-8")
        os.replace(tmp, mp)

    def _lock(self, run_id: int, worker: str) -> threading.Lock:
        return self._locks[hash((int(run_id), worker)) % len(self._locks)]

    # ---------- 大小 ----------
    def size(self, run_id: int, worker: str = DEFAULT_WORKER, *, created_at: Optional[datetime] = None) -> int:
        path, is_gz = self.locate(run_id, worker, created_at=created_at)
        if path is None:
            return 0
        if not is_gz:
            try:
                return path.stat().st_size
            except OSError:
                return 0
        meta = self._load_meta(path.with_suffix(""))
        if isinstance(meta.get("size"), int):
            return meta["size"]
        return _gzip_isize(path)

    def received(self, run_id: int, worker: str = DEFAULT_WORKER, *, created_at: Optional[datetime] = None) -> int:
        """已接收的逻辑字节数（含截断后丢弃的部分）"""
        worker = valid_worker(worker)
        meta = self._load_meta(self._plain(run_id, worker, created_at))
        if isinstance(meta.get("logical"), int):
            return meta["logical"]
        return self.size(run_id, worker, created_at=created_at)

    def is_truncated(self, run_id: int, worker: str = DEFAULT_WORKER, *, created_at: Optional[datetime] = None) -> bool:
        return bool(self._load_meta(self._plain(run_id, valid_worker(worker), created_at)).get("truncated"))

    def total_size(self, run_id: int, *, created_at: Optional[datetime] = None) -> int:
        return sum(self.size(run_id, w, created_at=created_at) for w in self.workers(run_id, created_at=created_at))

    # ---------- 写 ----------
    def append(self, run_id: int, worker: str, offset: int, data: bytes, *,
               received: Optional[int] = None, created_at: Optional[datetime] = None) -> AppendResult:
        worker = valid_worker(worker)
        if offset < 0:
            raise LogOffsetError(0)
        limit = int(settings.AGENT_RUN_LOG_MAX_BYTES)
        with self._lock(run_id, worker):
            plain = self._plain(run_id, worker, created_at)
            gz = plain.with_name(plain.name + ".gz")
            if not plain.exists() and gz.exists():
                self._decompress(gz, plain)
            if not plain.exists() and worker == DEFAULT_WORKER and self.legacy_path(run_id).exists():
                # 升级前开始写入旧路径的运行：把旧文件迁到新路径后继续追加
                plain.parent.mkdir(parents=True, exist_ok=True)
                with open(self.legacy_path(run_id), "rb") as src, open(plain, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            meta = self._load_meta(plain)
            physical = plain.stat().st_size if plain.exists() else 0
            current = received if received is not None else meta.get("logical", physical)
            current = int(current)
            if offset > current:
                raise LogOffsetError(current)
            if received is not None and not meta.get("truncated") and physical > current:
                # 调用方以数据库为准：文件比已确认 offset 长，说明上次写文件成功但 offset 没提交
                # （提交失败 / 并发冲突），截掉多余部分后再按 offset 追加，重试结果与一次成功相同
                with open(plain, "r+b") as f:
                    f.truncate(current)
                physical = current
            skip = current - offset
            data = data[skip:] if skip < len(data) else b""
            truncated = bool(meta.get("truncated"))
            if not data:
                return AppendResult(current, truncated, 0)
            others = sum(self.size(run_id, w, created_at=created_at)
                         for w in self.workers(run_id, created_at=created_at) if w != worker)
            room = 0 if truncated else max(0, limit - others - physical)
            write = data[:room]
            plain.parent.mkdir(parents=True, exist_ok=True)
            with open(plain, "ab") as f:
                if write:
                    f.write(write)
                if len(write) < len(data) and not truncated:
                    f.write(TRUNCATED_MARKER.format(limit=limit).encode("utf-8"))
                    truncated = True
            new = current + len(data)
            if truncated or "logical" in meta:
                meta.update(logical=new, truncated=truncated)
                self._save_meta(plain, meta)
            return AppendResult(new, truncated, len(write))

    # ---------- 读 ----------
    def _open(self, path: Path, is_gz: bool):
        return gzip.open(path, "rb") if is_gz else open(path, "rb")

    def read(self, run_id: int, worker: str = DEFAULT_WORKER, offset: int = 0, limit: int = 64 * 1024, *,
             created_at: Optional[datetime] = None) -> bytes:
        path, is_gz = self.locate(run_id, worker, created_at=created_at)
        if path is None or limit <= 0:
            return b""
        try:
            with self._open(path, is_gz) as f:
                if offset:
                    f.seek(offset)
                return f.read(limit)
        except (OSError, EOFError):
            return b""

    def open_stream(self, run_id: int, worker: str = DEFAULT_WORKER, offset: int = 0, *,
                    chunk_size: int = 64 * 1024, end: Optional[int] = None,
                    created_at: Optional[datetime] = None) -> Iterator[bytes]:
        """从 offset 起按块读取（未压缩字节）；end 为不含的上界（None = 读到文件末尾）"""
        path, is_gz = self.locate(run_id, worker, created_at=created_at)
        if path is None:
            return
        try:
            f = self._open(path, is_gz)
        except OSError:
            return
        with f:
            try:
                if offset:
                    f.seek(offset)
                pos = offset
                while end is None or pos < end:
                    n = chunk_size if end is None else min(chunk_size, end - pos)
                    chunk = f.read(n)
                    if not chunk:
                        break
                    pos += len(chunk)
                    yield chunk
            except (OSError, EOFError):
                return

    def read_block(self, run_id: int, worker: str, start: int, end: int, *,
                   created_at: Optional[datetime] = None) -> bytes:
        """[start, end) 的未压缩字节（倒读用）"""
        return self.read(run_id, worker, start, max(0, end - start), created_at=created_at)

    def is_gzip(self, run_id: int, worker: str = DEFAULT_WORKER, *, created_at: Optional[datetime] = None) -> bool:
        return self.locate(run_id, worker, created_at=created_at)[1]

    # ---------- 压缩与清理 ----------
    def _decompress(self, gz: Path, plain: Path) -> None:
        tmp = plain.with_name(plain.name + ".tmp")
        with gzip.open(gz, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst)
        os.replace(tmp, plain)
        gz.unlink(missing_ok=True)

    def compress(self, run_id: int, *, created_at: Optional[datetime] = None, run_dir: Optional[Path] = None) -> int:
        """把运行目录下的普通日志压缩为 .log.gz，返回压缩的文件数"""
        d = run_dir or self.run_dir(run_id, created_at)
        if not d.is_dir():
            return 0
        n = 0
        for plain in sorted(d.glob("*.log")):
            worker = plain.stem
            if not WORKER_RE.match(worker):
                continue
            with self._lock(run_id, worker):
                if not plain.exists():
                    continue
                size = plain.stat().st_size
                gz = plain.with_name(plain.name + ".gz")
                tmp = gz.with_name(gz.name + ".tmp")
                with open(plain, "rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(tmp, gz)
                meta = self._load_meta(plain)
                meta["size"] = size
                self._save_meta(plain, meta)
                plain.unlink(missing_ok=True)
                n += 1
        return n

    def run_dirs(self) -> Iterator[Tuple[int, Path]]:
        root = self.root
        if not root.is_dir():
            return
        for month in sorted(p for p in root.iterdir() if _MONTH_RE.match(p.name)):
            for d in month.iterdir():
                m = re.fullmatch(r"run_(\d+)", d.name)
                if m and d.is_dir():
                    yield int(m.group(1)), d

    def remove_months_before(self, cutoff: datetime) -> int:
        """删除早于 cutoff 所在月份之前的整月目录（按月保留），返回删除的目录数"""
        root = self.root
        if not root.is_dir():
            return 0
        keep_from = cutoff.strftime("%Y%m")
        removed = 0
        for p in root.iterdir():
            if _MONTH_RE.match(p.name) and p.name < keep_from and p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
        return removed


def _worker_of(filename: str) -> Optional[str]:
    for suffix in (".log.gz", ".log"):
        if filename.endswith(suffix):
            w = filename[: -len(suffix)]
            return w if WORKER_RE.match(w) else None
    return None


def _worker_sort_key(w: str):
    m = re.fullmatch(r"([A-Za-z_.-]*)(\d+)", w)
    return (m.group(1), int(m.group(2)), w) if m else (w, -1, w)


def _gzip_isize(path: Path) -> int:
    """gzip 尾部记录的未压缩大小（mod 2^32；超过 4 GiB 时退回解压计数）"""
    try:
        with open(path, "rb") as f:
            f.seek(-4, os.SEEK_END)
            isize = int.from_bytes(f.read(4), "little")
        if path.stat().st_size < (1 << 31):
            return isize
    except OSError:
        return 0
    total = 0
    with gzip.open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                return total
            total += len(b)


_store: Optional[LocalLogStore] = None


def get_log_store() -> LocalLogStore:
    global _store
    if _store is None:
        _store = LocalLogStore()
    return _store


def maintain(db, now: Optional[datetime] = None) -> Dict[str, int]:
    """周期维护（run_reaper.gc_tick 调用）：终态运行的日志压缩 + 按月保留清理。"""
    from datetime import timedelta
    from app.models import TaskInstance
    from app.services.run_state import TERMINAL_STATUSES

    now = now or cn_now()
    store = get_log_store()
    out = {"compressed": 0, "removed_months": 0}
    if settings.RUN_LOG_GZIP:
        cutoff = now - timedelta(seconds=max(0, settings.RUN_LOG_GZIP_DELAY_SECONDS))
        pending = {rid: d for rid, d in store.run_dirs() if any(d.glob("*.log"))}
        ids = list(pending)
        for i in range(0, len(ids), 500):
            rows = (db.query(TaskInstance.id)
                    .filter(TaskInstance.id.in_(ids[i:i + 500]),
                            TaskInstance.status.in_(list(TERMINAL_STATUSES)),
                            TaskInstance.finished_at < cutoff).all())
            for (rid,) in rows:
                out["compressed"] += store.compress(rid, run_dir=pending[rid])
    days = settings.RUN_LOG_RETENTION_DAYS
    if days and days > 0:
        out["removed_months"] = store.remove_months_before(now - timedelta(days=days))
        out["removed_legacy_logs"] = remove_legacy_task_logs(days, logs_dir=store.legacy_dir)
    return out


def remove_legacy_task_logs(days: int, now_ts: Optional[float] = None,
                            logs_dir: Optional[Path] = None) -> int:
    """旧执行器日志 {UPLOAD_DIR}/_task_logs/task_*.log：修改时间早于保留期的删除（与新路径共用
    RUN_LOG_RETENTION_DAYS；原 worker._task_log_cleanup_loop 与 TASK_LOG_RETENTION_DAYS 已合并到这里）。"""
    import time

    if not days or days <= 0:
        return 0
    logs_dir = Path(logs_dir) if logs_dir is not None else get_log_store().legacy_dir
    if not logs_dir.is_dir():
        return 0
    cutoff = (now_ts if now_ts is not None else time.time()) - days * 86400
    removed = 0
    for f in logs_dir.glob("task_*.log"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError:
            continue
    return removed

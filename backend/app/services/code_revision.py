"""
代码版本与代码包存储（V3 计划 4.2，P1）

- 每次派发任务前，把爬虫当前代码目录打成一个代码包，记为 code_revision，并把 task_instance.revision_id 钉住；
  相同内容得到相同摘要，代码包只存一份（{UPLOAD_DIR}/artifacts/<digest>.tar.gz）。
- 执行器不再直接在可变的代码目录里运行：本地 / SSH / Docker 先把代码包解到任务工作目录
  （{UPLOAD_DIR}/_run_work/<run_id>/code）再运行或上传；Agent 的 /code 下载按 revision 返回同一个代码包。
  派发之后再修改代码目录，不影响已派发的任务。

确定性打包（同内容同摘要）：
- tar 内顶层目录固定为 ``code/``（与 Agent 的解包约定一致）；
- 按路径排序；mtime 固定为 1980-01-01、uid/gid 为 0、属主名为空；权限只保留可执行位（0755 / 0644）；
- 排除 .git、__pycache__、logs 目录、.pytest_cache / .mypy_cache，以及 *.pyc / *.pyo / *.log / .DS_Store；
  符号链接跳过（Agent 拒绝链接成员）；
- 摘要 = 未压缩 tar 流的 sha256；gzip 头的 mtime 固定为 0，因此压缩后的文件也是确定的。

回收（gc，周期任务）：版本不是其爬虫的最新版本、没有活跃运行引用、最近使用时间早于保留期 → 标记 purged；
某个摘要不再被任何 ready 版本引用时删除代码包文件（引用计数）。同时清理终态任务的工作目录与过期的 event_outbox。
"""
import gzip
import hashlib
import io
import logging
import os
import shutil
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Dict, Iterator, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.time_utils import cn_now
from app.models import CodeRevision, EventOutbox, TaskInstance
from app.services.code_dir import existing_spider_code_dir

logger = logging.getLogger(__name__)

ARCHIVE_ROOT = "code"
FIXED_MTIME = 315532800  # 1980-01-01T00:00:00Z
EXCLUDE_DIRS = frozenset({".git", "__pycache__", "logs", ".pytest_cache", ".mypy_cache"})
EXCLUDE_FILE_NAMES = frozenset({".DS_Store"})
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".log")
ORPHAN_GRACE_SECONDS = 86400

# 进程内互斥：打包落盘 + 版本提交 与 回收删除文件 互不交叉
_STORE_LOCK = threading.RLock()


class RevisionUnavailable(ValueError):
    """版本的代码包不存在（已回收或丢失）"""


def _upload_root() -> Path:
    return Path(os.path.abspath(settings.UPLOAD_DIR))


def artifacts_dir() -> Path:
    return _upload_root() / "artifacts"


def workdir_root() -> Path:
    return _upload_root() / "_run_work"


def artifact_key(digest: str) -> str:
    return f"artifacts/{digest}.tar.gz"


def artifact_path(rev_or_key) -> Path:
    key = rev_or_key.artifact_key if hasattr(rev_or_key, "artifact_key") else str(rev_or_key)
    return _upload_root() / key


# ==================== 确定性打包 ====================

def _excluded_file(name: str) -> bool:
    return name in EXCLUDE_FILE_NAMES or name.endswith(EXCLUDE_SUFFIXES)


def iter_code_entries(code_dir: str) -> Iterator[Tuple[str, str, bool]]:
    """按路径排序遍历代码目录，产出 (相对路径 posix, 绝对路径, 是否目录)；跳过排除项与符号链接"""
    root = os.path.abspath(code_dir)

    def _walk(cur: str, rel: str):
        try:
            names = sorted(os.listdir(cur))
        except OSError as e:
            logger.warning(f"读取目录失败 {cur}: {e}")
            return
        for name in names:
            full = os.path.join(cur, name)
            child_rel = f"{rel}/{name}" if rel else name
            if os.path.islink(full):
                logger.info(f"打包跳过符号链接: {child_rel}")
                continue
            if os.path.isdir(full):
                if name in EXCLUDE_DIRS:
                    continue
                yield child_rel, full, True
                yield from _walk(full, child_rel)
            elif os.path.isfile(full):
                if _excluded_file(name):
                    continue
                yield child_rel, full, False

    yield from _walk(root, "")


class _HashingWriter:
    """tar 流 → sha256（摘要）+ gzip 文件（代码包）"""

    def __init__(self, gz):
        self._gz = gz
        self.sha = hashlib.sha256()

    def write(self, data):
        self.sha.update(data)
        self._gz.write(data)
        return len(data)


def _tarinfo(name: str, is_dir: bool, size: int = 0, executable: bool = False) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE if is_dir else tarfile.REGTYPE
    info.size = 0 if is_dir else size
    info.mtime = FIXED_MTIME
    info.mode = 0o755 if (is_dir or executable) else 0o644
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


@dataclass
class PackResult:
    digest: str
    tmp_path: Path
    requirements_digest: Optional[str]
    file_count: int


def pack_directory(code_dir: str, out_dir: Optional[Path] = None) -> PackResult:
    """把代码目录确定性地打成 tar.gz（写到 out_dir 下的临时文件），返回摘要等信息"""
    out_dir = out_dir or (artifacts_dir() / ".tmp")
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = out_dir / f"{uuid.uuid4().hex}.tar.gz.part"
    req_digest = None
    count = 0
    try:
        with open(tmp_path, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            sink = _HashingWriter(gz)
            with tarfile.open(fileobj=sink, mode="w|", format=tarfile.GNU_FORMAT) as tar:
                tar.addfile(_tarinfo(ARCHIVE_ROOT, True))
                for rel, full, is_dir in iter_code_entries(code_dir):
                    name = f"{ARCHIVE_ROOT}/{rel}"
                    if is_dir:
                        tar.addfile(_tarinfo(name, True))
                        continue
                    try:
                        with open(full, "rb") as f:
                            data = f.read()
                        executable = bool(os.stat(full).st_mode & 0o111)
                    except OSError as e:
                        logger.warning(f"打包跳过无法读取的文件 {rel}: {e}")
                        continue
                    if rel == "requirements.txt":
                        req_digest = hashlib.sha256(data).hexdigest()
                    tar.addfile(_tarinfo(name, False, len(data), executable), io.BytesIO(data))
                    count += 1
        return PackResult(sink.sha.hexdigest(), tmp_path, req_digest, count)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _store(pack: PackResult) -> Path:
    """临时包 → artifacts/<digest>.tar.gz（已存在则复用，丢弃临时文件）"""
    final = artifacts_dir() / f"{pack.digest}.tar.gz"
    final.parent.mkdir(parents=True, exist_ok=True)
    if final.exists():
        pack.tmp_path.unlink(missing_ok=True)
    else:
        os.replace(pack.tmp_path, final)
    return final


# ==================== 版本记录 ====================

def snapshot_spider(db, spider, created_by: Optional[int] = None, source: str = "snapshot") -> CodeRevision:
    """把爬虫当前代码目录打包成版本（内容未变则复用已有版本）。会提交 db。"""
    code_dir = existing_spider_code_dir(spider.project_id, spider.id)
    if not code_dir:
        raise ValueError("爬虫代码目录不存在，请先上传代码或克隆Git仓库")
    pack = pack_directory(code_dir)
    for _ in range(5):
        with _STORE_LOCK:
            final = _store(pack) if pack.tmp_path.exists() else artifact_path(artifact_key(pack.digest))
            if not final.exists():
                # 极少见：复用的文件在提交前被回收删掉了，重新打包
                pack = pack_directory(code_dir)
                continue
            size = final.stat().st_size
            now = cn_now()
            rev = (db.query(CodeRevision)
                   .filter(CodeRevision.spider_id == spider.id, CodeRevision.digest == pack.digest).first())
            if rev:
                rev.last_used_at = now
                if rev.status != "ready":
                    rev.status = "ready"
                    rev.artifact_key = artifact_key(pack.digest)
                    rev.size = size
                db.commit()
                return rev
            seq = (db.query(func.max(CodeRevision.seq)).filter(CodeRevision.spider_id == spider.id).scalar() or 0) + 1
            rev = CodeRevision(
                project_id=spider.project_id, spider_id=spider.id, seq=seq, digest=pack.digest,
                artifact_key=artifact_key(pack.digest), size=size, source=source,
                requirements_digest=pack.requirements_digest, status="ready",
                created_by=created_by, created_at=now, last_used_at=now,
            )
            db.add(rev)
            try:
                db.commit()
            except IntegrityError:
                # 并发派发同时写入了同一版本 / 同一 seq：回滚后重查
                db.rollback()
                continue
            logger.info(f"爬虫 {spider.id} 新代码版本 #{seq} digest={pack.digest[:12]} files={pack.file_count}")
            return rev
    raise RuntimeError("写入代码版本失败（并发冲突重试次数已用完）")


def get_revision(db, revision_id) -> Optional[CodeRevision]:
    if not revision_id:
        return None
    return db.query(CodeRevision).filter(CodeRevision.id == int(revision_id)).first()


def touch_revision(db, rev: CodeRevision):
    rev.last_used_at = cn_now()


def ensure_available(rev: CodeRevision) -> Path:
    path = artifact_path(rev)
    if rev.status != "ready" or not path.exists():
        raise RevisionUnavailable(f"代码版本 #{rev.seq}（{rev.digest[:12]}）的代码包已回收或丢失")
    return path


# ==================== 解包到任务工作目录 ====================

def _extract(archive: Path, dest: Path):
    """只解普通文件与目录；拒绝绝对路径、..、链接与特殊文件（代码包由本模块生成，这里是兜底校验）"""
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            name = m.name.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise ValueError(f"代码包包含非法路径: {m.name}")
            if not (m.isfile() or m.isdir()):
                raise ValueError(f"代码包包含非普通文件: {m.name}")
        tar.extractall(dest, members=members, filter="data")


def run_workdir(run_id) -> Path:
    return workdir_root() / str(int(run_id))


def prepare_run_workdir(run_id, rev: CodeRevision) -> str:
    """把版本的代码包解到 {UPLOAD_DIR}/_run_work/<run_id>/，返回其中 code 目录的路径"""
    archive = ensure_available(rev)
    dest = run_workdir(run_id)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        _extract(archive, dest)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return str(dest / ARCHIVE_ROOT)


# ==================== 回收 ====================

def gc(db, now=None) -> Dict[str, int]:
    """回收过期代码包、终态任务的工作目录与过期 outbox。返回各项计数。"""
    from app.services.run_state import ACTIVE_STATUSES, TERMINAL_STATUSES

    now = now or cn_now()
    stats = {"revisions_purged": 0, "artifacts_deleted": 0, "workdirs_deleted": 0, "outbox_deleted": 0}

    days = settings.CODE_REVISION_RETENTION_DAYS
    if days and days > 0:
        cutoff = now - timedelta(days=days)
        latest = dict(db.query(CodeRevision.spider_id, func.max(CodeRevision.seq))
                      .group_by(CodeRevision.spider_id).all())
        in_use = {rid for (rid,) in db.query(TaskInstance.revision_id)
                  .filter(TaskInstance.revision_id.isnot(None),
                          TaskInstance.status.in_(list(ACTIVE_STATUSES))).distinct()}
        candidates = (db.query(CodeRevision)
                      .filter(CodeRevision.status == "ready",
                              func.coalesce(CodeRevision.last_used_at, CodeRevision.created_at) < cutoff)
                      .all())
        purged_digests = set()
        for rev in candidates:
            if rev.id in in_use or latest.get(rev.spider_id) == rev.seq:
                continue
            rev.status = "purged"
            purged_digests.add(rev.digest)
            stats["revisions_purged"] += 1
        db.commit()
        with _STORE_LOCK:
            for digest in purged_digests:
                still_ready = db.query(CodeRevision.id).filter(
                    CodeRevision.digest == digest, CodeRevision.status == "ready").first()
                if still_ready:
                    continue
                path = artifact_path(artifact_key(digest))
                if path.exists():
                    path.unlink()
                    stats["artifacts_deleted"] += 1

    # 孤儿文件：没有任何 ready 版本引用的代码包、中断留下的临时文件（宽限 1 天）
    adir = artifacts_dir()
    if adir.is_dir():
        ready_digests = {d for (d,) in db.query(CodeRevision.digest).filter(CodeRevision.status == "ready").distinct()}
        grace = time.time() - ORPHAN_GRACE_SECONDS
        with _STORE_LOCK:
            for f in list(adir.glob("*.tar.gz")) + list((adir / ".tmp").glob("*.part")):
                try:
                    if f.stat().st_mtime >= grace:
                        continue
                    if f.suffix == ".part" or f.name[: -len(".tar.gz")] not in ready_digests:
                        f.unlink()
                        stats["artifacts_deleted"] += 1
                except OSError:
                    continue

    # 终态任务的工作目录
    wroot = workdir_root()
    if wroot.is_dir():
        keep_cutoff = now - timedelta(hours=max(settings.RUN_WORKDIR_RETENTION_HOURS, 0))
        for d in wroot.iterdir():
            if not d.is_dir() or not d.name.isdigit():
                continue
            row = db.query(TaskInstance.status, TaskInstance.finished_at).filter(
                TaskInstance.id == int(d.name)).first()
            if row is not None:
                if row[0] not in TERMINAL_STATUSES:
                    continue
                if row[1] and row[1] > keep_cutoff:
                    continue
            shutil.rmtree(d, ignore_errors=True)
            stats["workdirs_deleted"] += 1

    # 事件外发箱
    odays = settings.EVENT_OUTBOX_RETENTION_DAYS
    if odays and odays > 0:
        stats["outbox_deleted"] = (db.query(EventOutbox)
                                   .filter(EventOutbox.created_at < now - timedelta(days=odays))
                                   .delete(synchronize_session=False))
        db.commit()
    return stats

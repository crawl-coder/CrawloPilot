"""
代码包安全解压（S3）

- 只解压普通文件与目录；拒绝符号链接、硬链接、字符 / 块设备、FIFO 及其他特殊成员
- 拒绝绝对路径、Windows 盘符、`..` 路径段、空字节
- 累计解压大小与文件数设上限（防压缩炸弹），按实际写出的字节数计，不信任包内声明的大小
- `.git` 与 `__MACOSX` 路径段整体跳过：上传包里的 .git/config 可配置 hooks、过滤器、
  sshCommand，随后的 git 操作会执行其中的命令
- 自行逐个写文件（不调用 extractall），文件权限只保留可执行位
"""
import os
import shutil
import stat
import tarfile
import zipfile
from typing import Iterable, Tuple

# 上传包本身的大小上限（流式读取时判断）
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
# 解压后的累计大小与成员数上限
MAX_EXTRACT_BYTES = 500 * 1024 * 1024
MAX_EXTRACT_FILES = 10000

# 允许的扩展名（与前端 SpiderFormDialog 的 accept 保持一致：.zip .tar .tar.gz .tgz .tar.bz2）
ALLOWED_SUFFIXES = (".tar.gz", ".tar.bz2", ".tgz", ".zip", ".tar")

_SKIP_SEGMENTS = {".git", "__macosx"}
_CHUNK = 1024 * 1024


class ArchiveError(ValueError):
    """压缩包内容非法（返回给前端的说明文字）"""


def archive_suffix(filename: str) -> str:
    """返回匹配到的扩展名（小写），不支持时返回空串"""
    name = (filename or "").lower()
    for suffix in ALLOWED_SUFFIXES:
        if name.endswith(suffix):
            return suffix
    return ""


def _member_parts(name: str) -> Tuple[str, ...]:
    """校验成员路径并拆成路径段；非法时抛 ArchiveError"""
    if not name or "\x00" in name:
        raise ArchiveError("压缩包含非法路径")
    norm = name.replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        raise ArchiveError(f"压缩包不能包含绝对路径: {name}")
    parts = tuple(p for p in norm.split("/") if p not in ("", "."))
    if any(p == ".." for p in parts):
        raise ArchiveError(f"压缩包不能包含 .. 路径: {name}")
    return parts


def _should_skip(parts: Tuple[str, ...]) -> bool:
    return any(p.lower() in _SKIP_SEGMENTS for p in parts)


class _Budget:
    def __init__(self):
        self.bytes = 0
        self.files = 0

    def add_file(self):
        self.files += 1
        if self.files > MAX_EXTRACT_FILES:
            raise ArchiveError(f"压缩包文件数超过上限（{MAX_EXTRACT_FILES}）")

    def add_bytes(self, n: int):
        self.bytes += n
        if self.bytes > MAX_EXTRACT_BYTES:
            raise ArchiveError(f"解压后大小超过上限（{MAX_EXTRACT_BYTES // 1024 // 1024} MB）")


def _target(dest: str, parts: Tuple[str, ...]) -> str:
    target = os.path.join(dest, *parts)
    # 双保险：最终路径仍须位于目标目录内
    if os.path.commonpath([dest, os.path.abspath(target)]) != dest:
        raise ArchiveError("压缩包含非法路径")
    return target


def _write_stream(src, target: str, budget: _Budget, executable: bool):
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    if os.path.islink(parent) or os.path.lexists(target):
        # 目录里不会有链接（成员不允许是链接）；重复成员同样拒绝，避免覆盖语义不清
        raise ArchiveError("压缩包含重复或冲突的路径")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o755 if executable else 0o644)
    with os.fdopen(fd, "wb") as out:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            budget.add_bytes(len(chunk))
            out.write(chunk)


def _extract_tar(path: str, dest: str):
    budget = _Budget()
    with tarfile.open(path, "r:*") as tf:
        members: Iterable[tarfile.TarInfo] = tf.getmembers()
        # 先整体检查一遍：有任何非法成员就整个拒绝，不留半成品
        plan = []
        for m in members:
            parts = _member_parts(m.name)
            if not parts or _should_skip(parts):
                continue
            if m.issym() or m.islnk():
                raise ArchiveError(f"压缩包不能包含链接: {m.name}")
            if not (m.isfile() or m.isdir()):
                raise ArchiveError(f"压缩包不能包含设备、FIFO 等特殊文件: {m.name}")
            budget.add_file()
            if m.isfile():
                budget.add_bytes(m.size)
            plan.append((m, parts))
        budget = _Budget()
        for m, parts in plan:
            budget.add_file()
            target = _target(dest, parts)
            if m.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            src = tf.extractfile(m)
            if src is None:
                raise ArchiveError(f"无法读取压缩包成员: {m.name}")
            with src:
                _write_stream(src, target, budget, executable=bool(m.mode & 0o111))


def _extract_zip(path: str, dest: str):
    budget = _Budget()
    with zipfile.ZipFile(path) as zf:
        plan = []
        for info in zf.infolist():
            parts = _member_parts(info.filename)
            if not parts or _should_skip(parts):
                continue
            mode = (info.external_attr >> 16) & 0xFFFF
            # 只有 Unix 创建的 zip 才在高 16 位带文件类型；类型位为 0 时按普通文件 / 目录处理
            fmt = stat.S_IFMT(mode)
            if fmt == stat.S_IFLNK:
                raise ArchiveError(f"压缩包不能包含链接: {info.filename}")
            if fmt and fmt not in (stat.S_IFREG, stat.S_IFDIR):
                raise ArchiveError(f"压缩包不能包含设备、FIFO 等特殊文件: {info.filename}")
            budget.add_file()
            # 声明大小先粗筛一次；实际写出时还会按真实字节数再算
            budget.add_bytes(info.file_size)
            plan.append((info, parts, mode))
        budget = _Budget()
        for info, parts, mode in plan:
            budget.add_file()
            target = _target(dest, parts)
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            with zf.open(info) as src:
                _write_stream(src, target, budget, executable=bool(mode & 0o111))


def safe_extract(archive_path: str, suffix: str, dest: str):
    """把压缩包安全解压到 dest（dest 必须是新建的空目录）"""
    dest = os.path.realpath(dest)
    try:
        if suffix == ".zip":
            _extract_zip(archive_path, dest)
        else:
            _extract_tar(archive_path, dest)
    except (tarfile.TarError, zipfile.BadZipFile, EOFError) as e:
        raise ArchiveError(f"压缩包损坏或格式不正确: {e}")


def copy_tree_no_follow(src_dir: str, dst_dir: str):
    """把 src_dir 下的内容复制到 dst_dir；符号链接按链接本身复制，绝不跟随"""
    os.makedirs(dst_dir, exist_ok=True)
    for item in os.listdir(src_dir):
        src = os.path.join(src_dir, item)
        dst = os.path.join(dst_dir, item)
        if os.path.isdir(src) and not os.path.islink(src):
            shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst, follow_symlinks=False)

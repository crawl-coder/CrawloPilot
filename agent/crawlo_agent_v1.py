#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrawloPilot Agent v1（协议 /api/agent/v1，见 docs/designs/agent-protocol-v1.md）

单文件、纯标准库（Python >= 3.10，POSIX：Linux / macOS）。一键部署把本文件传到服务器上直接运行。
旧协议 Agent（agent/crawlo_agent.py，/api/v1/nodes/agent/*）保留不动，两套并存过渡。

进程模型（V3 计划 5.3）：
- 一个守护进程：enroll（首次）→ hello（每次启动，上报本机全部运行）→ heartbeat 循环 + claim 长轮询；
- 每个运行一个独立进程组：stdout/stderr 直接写 ``output.log``（不用管道），由一个极小的包装进程
  等待任务进程并写 ``exit.json``；守护进程重启不影响任务，启动时扫描 ``runs/*/run.json`` 接管；
- 事件按 seq 落盘（events.jsonl）后发送，未确认的重发；日志按字节 offset 上传，已确认 offset 落盘。

目录布局（默认 /var/lib/crawlo-agent，--data-dir 可改）：

    <data_dir>/
        agent.json              agent_id、server_id、服务器地址等身份信息
        token                   节点令牌（0600；只在这个文件和内存里）
        agent.lock              单实例锁
        cache/artifacts/        代码包缓存（<sha256>.tar.gz，按内容寻址；.part 为下载中）
        cache/venvs/            运行环境缓存（<env_key>/，只读共享；<env_key>.lock / .used）
        runs/<run_id>-<attempt>/   ← ${RUN_DIR}
            run.json            本地状态：spec、状态、pid、事件 seq、已确认日志 offset ……
            events.jsonl        事件（seq 递增；run.json 的 events_acked 之后的为待发）
            code/               代码包解出（文件只读）
            stats/              Crawlo 统计记录（STATS_RECORD_DIR）
            output.log          准备阶段说明 + 进程 stdout/stderr
            exit.json           包装进程写的退出记录

安全：节点令牌只在 <data-dir>/token（0600，位于任务运行目录 runs/<run>/ 之外）与内存中，不出现在命令行、
环境变量里，不传给任务进程；任务进程的环境变量按白名单构造（PATH、HOME、LANG、LC_*、TZ、TMPDIR + run spec 的 env），
不含任何 CRAWLO_AGENT_* / 令牌。Docker 运行只挂载代码（只读）、运行目录与 checkpoints/，看不到令牌文件。
当前为单用户模式（venv 任务与 Agent 同一用户运行）：任务代码仍能读取 Agent 可读的文件（含令牌文件），
hello 能力里如实声明 isolation=single_user（task_isolation()）；控制面据此禁止把该服务器设为全平台共享（计划决策 5）。

暂停（单机 SIGSTOP / docker pause / 分布式 crawlo cluster pause）：暂停期间本地运行超时冻结（paused_total 不计入），
心跳照常上报 state=paused 与 paused_s；暂停上限由控制面（RUN_PAUSE_MAX_SECONDS）判定并下发 stop，
Agent 收到 stop 时先恢复（SIGCONT / docker unpause）再终止。见 docs/designs/agent-protocol-v1.md「暂停语义」。
"""
from __future__ import annotations

import argparse
import fcntl
import gzip
import hashlib
import ipaddress
import json
import os
import platform
import random
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

AGENT_VERSION = "3.0.0rc1"
PROTOCOL_VERSION = 1
API_PREFIX = "/api/agent/v1"
DEFAULT_DATA_DIR = "/var/lib/crawlo-agent"
HEARTBEAT_FILE = "heartbeat"  # 心跳成功后更新的本地时间戳文件（容器健康检查用）
MIN_PYTHON = (3, 10)

REQUEST_TIMEOUT = 30            # 普通请求读超时（协议 3.5）
CLAIM_EXTRA_TIMEOUT = 10        # claim 读超时 = wait_s + 10
AUTH_RETRY_SECONDS = 60         # 401 后每 60 s 重试
LOG_CHUNK_BYTES = 256 * 1024    # 建议每块 ≤ 256 KiB（协议 8.4）
LOG_FLUSH_BEFORE_FINISH_S = 10  # 进程退出后先尽力把日志传完（最多 10 s）再发 finished
PREPARING_REFRESH_S = 240       # 准备阶段内每 4 分钟补发一次 preparing（协议 7.5：超过 5 分钟补发）
ERROR_MESSAGE_MAX = 4000
EVENTS_PER_REQUEST = 100

RUN_DIR_PLACEHOLDER = "${RUN_DIR}"
AGENT_DATA_DIR_PLACEHOLDER = "${AGENT_DATA_DIR}"
ENV_WHITELIST = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR")
BROWSER_EXTRAS = ("render", "stealth")
DOCKER_PYTHON = "python"                 # 官方 runner 镜像 PATH 指向 /opt/venv/bin
DOCKER_CONTAINER_CODE_DIR = "/app"       # 代码只读挂载
DOCKER_CONTAINER_RUN_DIR = "/work"       # 运行目录（stats / 临时文件）可写挂载
DOCKER_CONTAINER_DATA_DIR = "/agent-data"  # 检查点挂载（/agent-data/checkpoints）
DOCKER_DEFAULT_PYTHON = "3.12"
DOCKER_RUNNER_PREFIX = "crawlopilot/runner"
DOCKER_ENV_PREFIX = "crawlopilot/env"
REPORTED_STATES = ("preparing", "running", "paused", "stopping", "exited")
ACTIVE_STATES = ("preparing", "launching", "running", "paused", "stopping")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# ==================== 日志 ====================

_LOG_LOCK = threading.Lock()


def log(msg: str, level: str = "INFO") -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} [{level}] {msg}"
    with _LOG_LOCK:
        print(line, file=sys.stderr, flush=True)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ==================== 文件工具 ====================

def fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    """写临时文件 → fsync → rename（协议 4.3：令牌必须先原子写盘再使用）"""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchmod(fd, mode)
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.close(fd)
    os.replace(tmp, path)
    fsync_dir(path.parent)


def write_json(path: Path, obj: Any, mode: int = 0o644) -> None:
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8"), mode)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def rmtree_force(path: Path) -> None:
    """删除目录树；只读文件 / 目录（venv、代码）先恢复属主写权限"""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except OSError:
            pass
        return
    for root, dirs, _files in os.walk(path):
        for d in dirs:
            p = os.path.join(root, d)
            try:
                if not os.path.islink(p):
                    os.chmod(p, 0o700)
            except OSError:
                pass
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def make_read_only(path: Path) -> None:
    """去掉文件的写权限（目录保留，便于任务写 __pycache__ / logs 等）"""
    for root, _dirs, files in os.walk(path):
        for name in files:
            p = os.path.join(root, name)
            try:
                st = os.lstat(p)
                if not os.path.islink(p):
                    os.chmod(p, st.st_mode & ~0o222)
            except OSError:
                pass


def dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def tail_text(path: Path, max_bytes: int = 2000) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def file_size(path: Path) -> int:
    try:
        return os.stat(path).st_size
    except OSError:
        return 0


# ==================== 命令（与 backend/app/services/crawlo_command.py 的 argv_from_command 一致） ====================

def argv_from_command(command: dict, python: str, run_dir: str, data_dir: Optional[str] = None) -> List[str]:
    """由结构化 command 拼 argv（协议 7.2，不经 shell）。

    crawlo：[python, -m, crawlo.cli, run, <spider>, (--fresh), (-s K=V)*（按 K 排序）, (-a k=v)*（按 k 排序）, *args]
    script：[python|bash, <file>, *args]
    settings 值里的 ``${RUN_DIR}`` 替换为 run_dir；`${AGENT_DATA_DIR}`` 替换为 data_dir（未给出时保留）。
    后端 tests/test_agent_v1_client.py 断言与后端参考实现结果一致；改这里时同步改后端。
    """
    kind = command.get("kind")
    if kind == "script":
        head = ["bash"] if command.get("interpreter") == "bash" else [python]
        return [*head, command["file"], *command.get("args", [])]
    if kind != "crawlo":
        raise ValueError(f"未知的命令类型: {kind}")
    argv = [python, "-m", "crawlo.cli", "run", command["spider"]]
    if command.get("mode"):
        argv += ["--mode", str(command["mode"])]
    if command.get("fresh"):
        argv.append("--fresh")
    for key in sorted(command.get("settings") or {}):
        value = str(command["settings"][key]).replace(RUN_DIR_PLACEHOLDER, run_dir)
        if data_dir is not None:
            value = value.replace(AGENT_DATA_DIR_PLACEHOLDER, data_dir)
        argv += ["-s", f"{key}={value}"]
    for key in sorted(command.get("spider_args") or {}):
        argv += ["-a", f"{key}={command['spider_args'][key]}"]
    argv += list(command.get("args") or [])
    return argv


# ==================== 运行时辅助（venv / docker） ====================

def runtime_extras(runtime: Optional[dict]) -> List[str]:
    extras = (runtime or {}).get("extras") or []
    if not isinstance(extras, list):
        return []
    out: List[str] = []
    for item in extras:
        name = str(item).strip()
        if name and name not in out:
            out.append(name)
    return out


def browser_required(extras: List[str]) -> bool:
    return bool(set(extras or ()) & set(BROWSER_EXTRAS))


def runner_image(runtime: Optional[dict], prefix: str = DOCKER_RUNNER_PREFIX) -> str:
    """官方 runner 镜像：<prefix>:<crawlo版本>-py<python小版本>[-browser]"""
    rt = runtime or {}
    version = str(rt.get("crawlo_version") or "latest")
    version = re.sub(r"[^A-Za-z0-9_.-]", "-", version)
    python = str(rt.get("python") or DOCKER_DEFAULT_PYTHON)
    minor = ".".join(python.split(".")[:2])
    suffix = "-browser" if browser_required(runtime_extras(rt)) else ""
    return f"{prefix.rstrip('/')}:{version}-py{minor}{suffix}"


def docker_env_image(env_key: str, prefix: str = DOCKER_ENV_PREFIX) -> str:
    return f"{prefix.rstrip('/')}:{env_key}"


def compute_env_key(key_src: dict) -> str:
    return hashlib.sha256(json.dumps(key_src, sort_keys=True).encode()).hexdigest()[:24]


def crawlo_requirement(pin: Optional[str], extras: List[str], default_spec: str,
                       req_mentions_crawlo: bool) -> Optional[str]:
    """venv 安装的 crawlo 规格：钉住版本时带 extras（crawlo[render]==X）；否则按默认规格 / requirements。"""
    tag = f"[{','.join(extras)}]" if extras else ""
    if pin:
        return f"crawlo{tag}=={pin}"
    if not req_mentions_crawlo:
        base = default_spec or "crawlo"
        if extras and base.startswith("crawlo") and "[" not in base:
            return "crawlo" + tag + base[len("crawlo"):]
        return base
    # requirements 自己声明了 crawlo：需要 extras 时再显式安装 crawlo[extras]（同一次 pip 解析）
    return f"crawlo{tag}" if extras else None


def build_docker_env(spec_env: Optional[dict], base_env: Optional[dict] = None) -> Dict[str, str]:
    """容器环境变量：只带 LANG/LC_*/TZ + 镜像内约定的 PATH/VIRTUAL_ENV/HOME/TMPDIR + spec.env。"""
    src = os.environ if base_env is None else base_env
    env: Dict[str, str] = {}
    for key, value in src.items():
        if key in ("LANG", "LC_ALL", "TZ") or key.startswith("LC_"):
            env[key] = value
    env.update({
        "PATH": "/opt/venv/bin:/usr/local/bin:/usr/bin:/bin",
        "VIRTUAL_ENV": "/opt/venv",
        "HOME": DOCKER_CONTAINER_RUN_DIR,
        "TMPDIR": f"{DOCKER_CONTAINER_RUN_DIR}/tmp",
        "PYTHONUNBUFFERED": "1",
    })
    for key, value in (spec_env or {}).items():
        env[str(key)] = str(value)
    return env


def docker_exec(docker_bin: str, argv: List[str], **kwargs):
    """可注入的 Docker 命令执行函数（测试可替换本函数，或用 --docker-bin 指向 fake docker 脚本）"""
    return subprocess.run([docker_bin, *[str(a) for a in argv]], **kwargs)


def docker_popen(docker_bin: str, argv: List[str], **kwargs):
    return subprocess.Popen([docker_bin, *[str(a) for a in argv]], **kwargs)


def docker_logs_argv(container_id: str, since: Optional[str] = None) -> List[str]:
    argv = ["logs", "--follow", "--timestamps"]
    if since:
        argv += ["--since", str(since)]
    argv.append(str(container_id))
    return argv


def docker_run_argv(*, name: str, image: str, run_id: int, attempt: int, worker_id: str,
                    env_file: Path, code_dir: Path, run_dir: Path, container_cwd: str,
                    container_argv: List[str], limits: dict, browser: bool,
                    checkpoint_root: Optional[Path], pids_limit: int, shm_size: str,
                    uid: Optional[int] = None, gid: Optional[int] = None) -> List[str]:
    """拼 docker run -d 的 argv（除 docker 可执行文件本身；便于单测断言）"""
    args: List[str] = [
        "run", "-d", "--name", f"crawlopilot-{run_id}-{attempt}-{worker_id}",
        "--label", f"crawlopilot.run_id={run_id}",
        "--label", f"crawlopilot.attempt={attempt}",
        "--label", f"crawlopilot.worker_id={worker_id}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(int(pids_limit)), "--init",
    ]
    memory = (limits or {}).get("memory")
    if memory:
        args += ["--memory", str(memory)]
    cpus = (limits or {}).get("cpus")
    if cpus is not None:
        args += ["--cpus", str(cpus)]
    if browser:
        args += ["--shm-size", str(shm_size or "1g")]
    if uid is not None and gid is not None:
        args += ["--user", f"{int(uid)}:{int(gid)}"]
    args += [
        "--env-file", str(env_file),
        "-v", f"{code_dir}:{DOCKER_CONTAINER_CODE_DIR}:ro",
        "-v", f"{run_dir}:{DOCKER_CONTAINER_RUN_DIR}",
    ]
    if checkpoint_root is not None:
        args += ["-v", f"{checkpoint_root}:{DOCKER_CONTAINER_DATA_DIR}/checkpoints"]
    args += ["-w", container_cwd, str(image), *[str(a) for a in container_argv]]
    return args


_REDIS_CRED_RE = re.compile(r"(rediss?://[^/@\s:]*:)([^@\s/]+)(@)")


def mask_redis_url(url: Optional[str]) -> str:
    """日志 / 事件展示用：隐藏 Redis 密码（保留 scheme、用户名、主机、端口）"""
    if not url:
        return ""
    return _REDIS_CRED_RE.sub(r"\1***\3", str(url))


def redact_redis_text(text: Optional[str]) -> str:
    if not text:
        return ""
    return _REDIS_CRED_RE.sub(r"\1***\3", str(text))


def redact_argv(argv: List[str]) -> List[str]:
    return [redact_redis_text(a) for a in argv]


def redact_for_spec(spec: dict, text: Optional[str]) -> str:
    """按 spec.cluster.redis_url 与敏感 env 值额外隐藏完整地址与密码（即使输出单独打印了 URL / 密钥）"""
    out = redact_redis_text(text)
    if not out:
        return out
    cluster = (spec or {}).get("cluster") or {}
    url = cluster.get("redis_url")
    if url:
        if url in out:
            out = out.replace(url, mask_redis_url(url))
        m = _REDIS_CRED_RE.match(str(url))
        if m and m.group(2):
            out = out.replace(m.group(2), "***")
    for key, value in ((spec or {}).get("env") or {}).items():
        if not isinstance(value, str) or len(value) < 4:
            continue
        if re.search(r"(secret|token|password|passwd|api[_-]?key|access[_-]?key)", str(key), re.I):
            out = out.replace(value, "***")
    return out


def build_child_env(spec_env: Optional[dict], venv_dir: Optional[Path] = None,
                    base_env: Optional[dict] = None) -> Dict[str, str]:
    """任务进程环境变量：白名单（PATH、HOME、LANG、LC_*、TZ、TMPDIR）+ VIRTUAL_ENV + spec.env。

    不继承 Agent 自身环境的其他变量（节点令牌从不放进环境变量，这里也不会带入任何 CRAWLO_AGENT_*）。"""
    src = os.environ if base_env is None else base_env
    env: Dict[str, str] = {}
    for key, value in src.items():
        if key in ENV_WHITELIST or key.startswith("LC_"):
            env[key] = value
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["PYTHONUNBUFFERED"] = "1"  # stdout 直接写文件时及时落盘，日志才能实时上传；spec.env 可覆盖
    if venv_dir is not None:
        env["VIRTUAL_ENV"] = str(venv_dir)
        env["PATH"] = f"{venv_dir / 'bin'}{os.pathsep}{env['PATH']}"
    for key, value in (spec_env or {}).items():
        env[str(key)] = str(value)
    return env


# ==================== 代码包：校验与安全解包 ====================

class UnsafeArchive(Exception):
    pass


def tar_stream_sha256(path: Path) -> Optional[str]:
    """代码包摘要 = 解压后 tar 流的 SHA-256（协议 5.5），不是 .tar.gz 文件的"""
    h = hashlib.sha256()
    try:
        with gzip.open(path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
    except (OSError, EOFError, gzip.BadGzipFile, ValueError):
        return None
    return h.hexdigest()


def safe_extract(archive: Path, dest: Path, root: str = "code", max_bytes: int = 2 * 1024 ** 3,
                 max_members: int = 200_000) -> Path:
    """解包到 dest/<root>/：只接受普通文件与目录，拒绝绝对路径、``..``、符号链接、硬链接、设备文件、
    FIFO 和根目录以外的成员；限制解出总字节数与成员数。文件解出后只读。返回 dest/<root>。"""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    real_dest = os.path.realpath(dest)
    total = 0
    count = 0
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar:
            count += 1
            if count > max_members:
                raise UnsafeArchive(f"代码包成员超过 {max_members} 个")
            name = m.name
            if name.startswith("/") or name.startswith("\\") or re.match(r"^[A-Za-z]:", name):
                raise UnsafeArchive(f"代码包含绝对路径: {name!r}")
            while name.startswith("./"):
                name = name[2:]
            parts = [p for p in PurePosixPath(name).parts if p not in ("", ".")]
            if any(p == ".." for p in parts) or ".." in name.replace("\\", "/").split("/"):
                raise UnsafeArchive(f"代码包含上级路径: {m.name!r}")
            if not parts or parts[0] != root:
                raise UnsafeArchive(f"代码包成员不在 {root}/ 下: {m.name!r}")
            if m.issym() or m.islnk():
                raise UnsafeArchive(f"代码包含链接: {m.name!r}")
            if not (m.isfile() or m.isdir()):
                raise UnsafeArchive(f"代码包含特殊文件（设备 / FIFO 等）: {m.name!r}")
            target = os.path.join(real_dest, *parts)
            parent = os.path.dirname(target) if m.isfile() else target
            os.makedirs(parent, mode=0o755, exist_ok=True)
            if not os.path.realpath(parent).startswith(real_dest + os.sep) and os.path.realpath(parent) != real_dest:
                raise UnsafeArchive(f"代码包成员越界: {m.name!r}")
            if m.isdir():
                continue
            total += m.size
            if total > max_bytes:
                raise UnsafeArchive(f"代码包解出超过 {max_bytes} 字节")
            src = tar.extractfile(m)
            if src is None:
                raise UnsafeArchive(f"无法读取成员: {m.name!r}")
            mode = 0o555 if (m.mode & 0o111) else 0o444
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                with os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)
            finally:
                src.close()
            os.chmod(target, mode)
    out_root = dest / root
    out_root.mkdir(exist_ok=True)
    return out_root


def resolve_cwd(code_dir: Path, cwd_rel: Optional[str]) -> Path:
    rel = (cwd_rel or "").strip()
    if rel.startswith("/") or ".." in rel.replace("\\", "/").split("/"):
        raise ValueError(f"cwd_rel 不合法: {cwd_rel!r}")
    target = (code_dir / rel) if rel else code_dir
    real_code = os.path.realpath(code_dir)
    real = os.path.realpath(target)
    if real != real_code and not real.startswith(real_code + os.sep):
        raise ValueError(f"cwd_rel 越界: {cwd_rel!r}")
    if not os.path.isdir(real):
        raise ValueError(f"工作目录不存在: {cwd_rel!r}")
    return Path(real)


def read_latest_stats(stats_dir: Path) -> Optional[dict]:
    """${RUN_DIR}/stats 下最新一份 Crawlo 统计记录（{"spider","timestamp","stats":{...}}）"""
    try:
        files = [p for p in Path(stats_dir).glob("*.json") if p.is_file()]
    except OSError:
        return None
    for p in sorted(files, key=lambda p: (p.stat().st_mtime, p.name), reverse=True):
        data = read_json(p)
        if isinstance(data, dict):
            return data
    return None


def stats_reason(record: Optional[dict]) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    inner = record.get("stats") if isinstance(record.get("stats"), dict) else record
    for key in ("reason", "crawlo:reason", "finish_reason"):
        if inner.get(key):
            return str(inner[key])
    return None


# ==================== 进程工具 ====================

def proc_start_token(pid: int) -> Optional[str]:
    """进程启动时间标识（防 PID 复用）：Linux 取 /proc/<pid>/stat 的 starttime，其他平台取 ps lstart"""
    stat_path = f"/proc/{pid}/stat"
    if os.path.exists("/proc/self/stat"):
        try:
            with open(stat_path, "r") as f:
                data = f.read()
        except OSError:
            return None
        rest = data[data.rindex(")") + 2:].split()
        if rest and rest[0] == "Z":
            return None  # 僵尸进程视为已结束
        return f"linux:{rest[19]}" if len(rest) > 19 else None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-o", "stat=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    parts = out.split()
    if parts and parts[-1].startswith("Z"):
        return None
    return "ps:" + " ".join(parts[:-1])


def pid_alive(pid: Optional[int], token: Optional[str]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    current = proc_start_token(pid)
    if current is None:
        return False
    return token is None or current == token


def killpg(pgid: Optional[int], sig: int) -> bool:
    if not pgid:
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


# 包装进程：等任务进程结束，写 exit.json（退出码、信号、结束时间）。与任务同一进程组（组长），
# 忽略 SIGTERM / SIGINT / SIGHUP（安装空处理函数，exec 时自动恢复默认，任务进程不受影响），
# 这样 stop 时整组 SIGTERM 只结束任务、包装进程留下来记录退出码；SIGKILL 整组时一起结束（Agent 自己记录 -9）。
WRAPPER_CODE = r"""
import json, os, signal, subprocess, sys, time
d = sys.argv[1]
argv = sys.argv[3:]
def _noop(*_a):
    pass
for _s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(_s, _noop)
rec = {"exit_code": None, "signal": None, "error": None, "child_pid": None}
try:
    p = subprocess.Popen(argv)
    rec["child_pid"] = p.pid
    rc = p.wait()
except OSError as e:
    rc = 127
    rec["error"] = "无法启动任务进程: %s" % e
    sys.stderr.write("[crawlo-agent] %s\n" % rec["error"])
    sys.stderr.flush()
rec["exit_code"] = rc
rec["signal"] = -rc if rc < 0 else None
rec["finished_at"] = time.time()
tmp = os.path.join(d, ".exit.json.tmp")
with open(tmp, "w") as f:
    json.dump(rec, f)
    f.flush()
    os.fsync(f.fileno())
os.replace(tmp, os.path.join(d, "exit.json"))
sys.exit(rc if 0 <= rc < 256 else 1)
"""


# ==================== 本机信息 ====================

def probe_python(exe: str) -> Optional[Tuple[str, Tuple[int, int, int]]]:
    try:
        out = subprocess.run([exe, "-I", "-c", "import sys;print('%d.%d.%d' % sys.version_info[:3]);"
                                               "print(sys.executable)"],
                             capture_output=True, text=True, timeout=10, env={"PATH": os.environ.get("PATH", "")})
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    lines = out.stdout.strip().splitlines()
    try:
        ver = tuple(int(x) for x in lines[0].split("."))
    except (ValueError, IndexError):
        return None
    return exe, ver  # 保留调用方给的路径（venv 的 python 是符号链接，解析后会丢掉 venv）


def discover_pythons(extra: Optional[List[str]] = None) -> Dict[str, str]:
    """探测可用解释器：{"3.12": "/usr/bin/python3.12", ...}（只收 >= 3.10）"""
    candidates: List[str] = []
    for exe in extra or []:
        if exe:
            candidates.append(exe)
    for name in ["python3"] + [f"python3.{m}" for m in range(10, 16)]:
        found = shutil.which(name)
        if found:
            candidates.append(found)
    out: Dict[str, str] = {}
    seen = set()
    for exe in candidates:
        key = os.path.realpath(exe)
        if key in seen:
            continue
        seen.add(key)
        res = probe_python(exe)
        if not res:
            continue
        ver = res[1]
        if ver[:2] < MIN_PYTHON:
            continue
        out.setdefault(f"{ver[0]}.{ver[1]}", exe)
    return out


def docker_version(exe: str = "docker") -> Optional[str]:
    if not exe:
        return None
    try:
        out = docker_exec(exe, ["version", "--format", "{{.Client.Version}}"],
                          capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    v = out.stdout.strip()
    return v or None


def _sysctl(name: str) -> Optional[int]:
    try:
        out = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class ResourceProbe:
    """资源采集（Linux 读 /proc，macOS 用 sysctl / vm_stat；拿不到的键省略）"""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self._last_cpu: Optional[Tuple[int, int]] = None
        self._work_bytes: Optional[int] = None
        self._work_at = 0.0

    def _cpu_percent(self) -> Optional[float]:
        try:
            with open("/proc/stat") as f:
                fields = [int(x) for x in f.readline().split()[1:]]
        except (OSError, ValueError):
            try:
                load1 = os.getloadavg()[0]
                return round(min(100.0, load1 / max(1, os.cpu_count() or 1) * 100), 1)
            except OSError:
                return None
        idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
        total = sum(fields)
        prev, self._last_cpu = self._last_cpu, (idle, total)
        if not prev or total <= prev[1]:
            return None
        return round(100.0 * (1 - (idle - prev[0]) / (total - prev[1])), 1)

    @staticmethod
    def _memory() -> Tuple[Optional[int], Optional[int]]:
        try:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, _, v = line.partition(":")
                    info[k] = int(v.split()[0]) * 1024
            total = info.get("MemTotal")
            avail = info.get("MemAvailable", info.get("MemFree"))
            return total, (total - avail) if total and avail is not None else None
        except (OSError, ValueError):
            pass
        total = _sysctl("hw.memsize")
        used = None
        try:
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
            page = int(re.search(r"page size of (\d+)", out).group(1))
            pages = {k.strip(): int(v.strip().rstrip(".")) for k, v in
                     (line.split(":", 1) for line in out.splitlines()[1:] if ":" in line)
                     if v.strip().rstrip(".").isdigit()}
            free = sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative")) * page
            if total:
                used = max(0, total - free)
        except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
            pass
        return total, used

    def collect(self) -> dict:
        res: Dict[str, Any] = {"cpu_count": os.cpu_count() or 1}
        cpu = self._cpu_percent()
        if cpu is not None:
            res["cpu_percent"] = cpu
        try:
            res["load1"] = round(os.getloadavg()[0], 2)
        except OSError:
            pass
        total, used = self._memory()
        if total:
            res["memory_total"] = total
            if used is not None:
                res["memory_used"] = used
                res["memory_percent"] = round(100.0 * used / total, 1)
        try:
            du = shutil.disk_usage(self.data_dir)
            res["disk_total"] = du.total
            res["disk_free"] = du.free
            res["disk_percent"] = round(100.0 * (du.total - du.free) / du.total, 1) if du.total else 0.0
        except OSError:
            pass
        if self._work_bytes is None or time.time() - self._work_at > 300:
            self._work_bytes = dir_size(self.data_dir / "runs")
            self._work_at = time.time()
        res["work_dir_bytes"] = self._work_bytes
        return res


def os_info() -> dict:
    sysname = platform.system()
    version = platform.release()
    if sysname == "Linux":
        try:
            with open("/etc/os-release") as f:
                kv = dict(line.strip().split("=", 1) for line in f if "=" in line)
            pretty = kv.get("PRETTY_NAME", "").strip('"')
            if pretty:
                version = f"{pretty} ({platform.release()})"
        except OSError:
            pass
    elif sysname == "Darwin":
        version = f"macOS {platform.mac_ver()[0]} ({platform.release()})"
    return {"os": sysname, "os_version": version[:128], "arch": platform.machine()}


# ==================== HTTP ====================

class ApiError(Exception):
    def __init__(self, status: int, body: Any, headers: Optional[dict] = None):
        self.status = status
        self.body = body if isinstance(body, dict) else {}
        self.code = self.body.get("code")
        self.headers = headers or {}
        detail = self.body.get("detail") if self.body else (body if isinstance(body, str) else "")
        super().__init__(f"HTTP {status} {self.code or ''} {str(detail)[:300]}".strip())

    @property
    def transient(self) -> bool:
        return self.status == 429 or self.status >= 500


class NetError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随重定向：否则 Authorization 头会被带到别的地址"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def is_loopback_host(host: Optional[str]) -> bool:
    if not host:
        return False
    if host.lower() in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_server_url(url: str, insecure: bool) -> str:
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError(f"--server 必须是 http(s)://host[:port]：{url}")
    if p.scheme == "http" and not insecure and not is_loopback_host(p.hostname):
        raise ValueError("非回环地址必须使用 https（开发环境可加 --insecure 允许 http）")
    return url.rstrip("/")


class Http:
    def __init__(self, base: str, ca_file: Optional[str] = None):
        self.base = base.rstrip("/")
        self._token: Optional[str] = None
        self._lock = threading.Lock()
        handlers: List[Any] = [_NoRedirect()]
        if self.base.startswith("https"):
            ctx = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self._opener = urllib.request.build_opener(*handlers)

    def set_token(self, token: Optional[str]) -> None:
        with self._lock:
            self._token = token

    def _headers(self, auth: Optional[str], extra: Optional[dict]) -> dict:
        h = {"X-Agent-Version": AGENT_VERSION, "X-Agent-Protocol": str(PROTOCOL_VERSION),
             "X-Request-Id": uuid.uuid4().hex[:16], "User-Agent": f"crawlo-agent/{AGENT_VERSION}",
             "Accept": "application/json"}
        with self._lock:
            tok = auth or self._token
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        h.update(extra or {})
        return h

    def open(self, method: str, path: str, *, data: Optional[bytes] = None, headers: Optional[dict] = None,
             auth: Optional[str] = None, timeout: float = REQUEST_TIMEOUT):
        """返回 urllib 响应对象（调用方负责关闭）；HTTP 错误抛 ApiError，网络错误抛 NetError"""
        url = path if path.startswith("http") else self.base + path
        req = urllib.request.Request(url, data=data, method=method, headers=self._headers(auth, headers))
        try:
            return self._opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raw = b""
            try:
                raw = e.read()
            except Exception:
                pass
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                body = raw.decode("utf-8", errors="replace")[:500]
            if isinstance(body, dict) and isinstance(body.get("detail"), dict) and "code" in body["detail"]:
                body = body["detail"]
            raise ApiError(e.code, body, dict(e.headers or {})) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError, ssl.SSLError) as e:
            raise NetError(f"{method} {path}: {e}") from None

    def json(self, method: str, path: str, body: Any = None, *, auth: Optional[str] = None,
             timeout: float = REQUEST_TIMEOUT) -> Any:
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        resp = self.open(method, path, data=data, headers=headers, auth=auth, timeout=timeout)
        try:
            raw = resp.read()
        except (OSError, socket.timeout) as e:
            raise NetError(f"{method} {path}: 读响应失败 {e}") from None
        finally:
            resp.close()
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise NetError(f"{method} {path}: 响应不是 JSON") from None


def backoff_delay(failures: int) -> float:
    """1、2、4 … 60 s 封顶，±20% 抖动（协议 3.4）"""
    base = min(60.0, float(2 ** max(0, failures - 1)))
    return base * random.uniform(0.8, 1.2)


# ==================== 错误类型 ====================

class PrepareError(Exception):
    """准备失败 → finished(env_error)"""


class Aborted(Exception):
    """准备被中止（kill_runs cancel / 租约失效 / stop）"""


# ==================== 单个运行 ====================

class Run:
    def __init__(self, agent: "Agent", run_dir: Path, meta: dict):
        self.agent = agent
        self.dir = run_dir
        self.meta = meta
        self.lock = threading.RLock()
        self.proc: Optional[subprocess.Popen] = None     # 本守护进程启动的包装进程
        self.prep_proc: Optional[subprocess.Popen] = None
        self.wake = threading.Event()
        self.controls: deque = deque()                   # 来自心跳的指令（工作线程里执行）
        self.cancelled = threading.Event()               # kill_runs cancel
        self.thread: Optional[threading.Thread] = None
        self.uplink_failures = 0
        self.next_uplink_at = 0.0
        self.chunk_limit = LOG_CHUNK_BYTES
        self.last_token_check = 0.0

    # ---- 基本属性 ----
    @property
    def run_id(self) -> int:
        return int(self.meta["run_id"])

    @property
    def attempt(self) -> int:
        return int(self.meta["attempt"])

    @property
    def worker_id(self) -> str:
        return str(self.meta.get("worker_id") or (self.meta.get("spec") or {}).get("worker_id") or "w0")

    @property
    def worker_index(self) -> int:
        idx = self.meta.get("worker_index")
        if isinstance(idx, int):
            return idx
        wid = self.worker_id
        if wid.startswith("w") and wid[1:].isdigit():
            return int(wid[1:])
        return 0

    @property
    def key(self) -> Tuple[int, int, str]:
        return self.run_id, self.attempt, self.worker_id

    @property
    def distributed(self) -> bool:
        return (self.spec.get("mode") or "standalone") == "distributed"

    @property
    def runtime_kind(self) -> str:
        if self.meta.get("runtime_kind"):
            return str(self.meta["runtime_kind"])
        return str(((self.spec.get("runtime") or {}).get("kind")) or "venv")

    @property
    def spec(self) -> dict:
        return self.meta["spec"]

    @property
    def state(self) -> str:
        return self.meta.get("state", "preparing")

    @property
    def log_path(self) -> Path:
        return self.dir / "output.log"

    @property
    def events_path(self) -> Path:
        return self.dir / "events.jsonl"

    def save(self) -> None:
        with self.lock:
            write_json(self.dir / "run.json", self.meta, 0o600)

    def update(self, **fields) -> None:
        with self.lock:
            self.meta.update(fields)
            self.save()

    def note(self, msg: str) -> None:
        """Agent 的说明写进运行日志（准备阶段、超时、停止），用户在日志里能看到"""
        line = f"[crawlo-agent {datetime.now().strftime('%H:%M:%S')}] {msg}\n".encode("utf-8")
        try:
            fd = os.open(str(self.log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError:
            pass
        self.agent.uplink_wake.set()

    # ---- 事件 ----
    def add_event(self, etype: str, data: Optional[dict] = None) -> int:
        """事件先落盘（events.jsonl + run.json 的 event_seq），再由上行线程按 seq 串行发送"""
        with self.lock:
            if self.meta.get("discarded"):
                return 0
            seq = int(self.meta.get("event_seq") or 0) + 1
            ev = {"seq": seq, "type": etype, "at": now_iso(), "data": data or {}}
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self.meta["event_seq"] = seq
            if etype == "finished":
                self.meta["finished_enqueued"] = True
            self.save()
        self.agent.uplink_wake.set()
        return seq

    def pending_events(self) -> List[dict]:
        acked = int(self.meta.get("events_acked") or 0)
        out = []
        try:
            with open(self.events_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue  # 崩溃时写了半行：该 seq 没有计入 event_seq，丢弃
                    if int(ev.get("seq", 0)) > acked:
                        out.append(ev)
        except OSError:
            pass
        seen = set()
        uniq = []
        for ev in sorted(out, key=lambda e: e["seq"]):
            if ev["seq"] not in seen and ev["seq"] <= int(self.meta.get("event_seq") or 0):
                seen.add(ev["seq"])
                uniq.append(ev)
        return uniq

    def report(self) -> Optional[dict]:
        st = self.state
        if self.meta.get("discarded") or st in ("done",):
            return None
        if st == "launching":
            st = "preparing"
        if st not in REPORTED_STATES:
            return None
        item = {"run_id": self.run_id, "attempt": self.attempt, "state": st,
                "log_offset": int(self.meta.get("log_offset") or 0)}
        if self.distributed or self.worker_id != "w0":
            item["worker_id"] = self.worker_id
        if self.meta.get("pid"):
            item["pid"] = int(self.meta["pid"])
        if st == "paused" and self.meta.get("paused_since"):
            # 增量字段（旧控制面忽略）：本次暂停已持续的秒数
            item["paused_s"] = max(0, int(time.time() - float(self.meta["paused_since"])))
        return item

    @property
    def occupies_slot(self) -> bool:
        return self.state in ACTIVE_STATES and not self.meta.get("discarded")

    # ---- 控制（心跳线程调用；实际动作在工作线程） ----
    def control(self, action: str, **kw) -> None:
        self.controls.append((action, kw))
        if action in ("stop", "kill"):
            self.meta["stop_requested"] = True  # 准备阶段据此放弃启动
            self.save()
        self.wake.set()
        proc = self.prep_proc
        if action in ("stop", "kill", "cancel") and proc is not None and proc.poll() is None:
            killpg(proc.pid, signal.SIGKILL)

    def check_abort(self) -> None:
        if self.cancelled.is_set():
            raise Aborted("cancel")
        if self.meta.get("lease_lost"):
            raise Aborted("lease_lost")
        if self.meta.get("stop_requested"):
            raise Aborted("stop")


# ==================== Agent ====================

class Agent:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.data_dir = Path(args.data_dir).expanduser().resolve()
        self.runs_dir = self.data_dir / "runs"
        self.art_dir = self.data_dir / "cache" / "artifacts"
        self.venv_dir = self.data_dir / "cache" / "venvs"
        self.server_url = check_server_url(args.server, args.insecure)
        self.http = Http(self.server_url, args.ca_file)
        self.slots = max(0, int(args.slots))
        self.stopping = threading.Event()
        self.uplink_wake = threading.Event()
        self.claim_wake = threading.Event()
        self.runs: Dict[Tuple[int, int], Run] = {}
        self.runs_lock = threading.RLock()
        self.identity: dict = {}
        self.boot_id = uuid.uuid4().hex
        self.hb_seq = 0
        self.pending_acks: List[str] = []
        # 3.0.x：指令也随 claim 响应下发（协议 6.4）。心跳线程与领取线程都会处理指令，用锁串行；
        # seen_cmds = 最近收到过的指令 id（随 claim 请求带上，控制面不会因它们提前返回长轮询）
        self.cmd_lock = threading.RLock()
        self.seen_cmds: deque = deque(maxlen=200)
        self.claim_commands = True  # 控制面是否支持 claim 下发指令（响应里没有 commands 字段 = 旧控制面）
        self.need_hello = True
        self.auth_failed = False
        self.upgrade_required = False
        self.drain = False
        self.heartbeat_interval = 15
        self.claim_wait = 25
        self.limits = {"log_chunk_max_bytes": 1024 * 1024, "run_log_max_bytes": 200 * 1024 * 1024}
        self.handled_total = 0
        self.resources = ResourceProbe(self.data_dir)
        self._art_locks: Dict[str, threading.Lock] = {}
        self._art_guard = threading.Lock()
        self._venv_guard = threading.Lock()
        self._venv_locks: Dict[str, threading.Lock] = {}
        self._docker_guard = threading.Lock()
        self._docker_locks: Dict[str, threading.Lock] = {}
        self._lock_fd: Optional[int] = None
        self.docker_bin = getattr(args, "docker_bin", None) or os.environ.get("CRAWLO_AGENT_DOCKER_BIN") or "docker"
        self.docker_env_dir = self.data_dir / "cache" / "docker-envs"
        self.docker_pids_limit = int(getattr(args, "docker_pids_limit", 0) or 512)
        self.docker_shm_size = str(getattr(args, "docker_shm_size", None) or "1g")
        self.docker_image_keep = int(getattr(args, "docker_image_keep", None) or 5)
        self._last_gc = 0.0
        self.python_override = args.python or os.environ.get("CRAWLO_AGENT_PYTHON") or None
        self.pythons: Dict[str, str] = {}
        self.has_token = False

    # ---------------- 启动 ----------------
    def setup_dirs(self) -> None:
        for d in (self.data_dir, self.runs_dir, self.art_dir, self.venv_dir, self.docker_env_dir):
            d.mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)

    def acquire_instance_lock(self) -> None:
        fd = os.open(str(self.data_dir / "agent.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise SystemExit(f"另一个 Agent 正在使用 {self.data_dir}（agent.lock 被占用）")
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._lock_fd = fd

    @property
    def token_path(self) -> Path:
        return self.data_dir / "token"

    def load_identity(self) -> None:
        self.identity = read_json(self.data_dir / "agent.json", {}) or {}
        if not self.identity.get("agent_id"):
            self.identity["agent_id"] = uuid.uuid4().hex  # 每个安装一次，持久化
            write_json(self.data_dir / "agent.json", self.identity, 0o600)
        try:
            token = self.token_path.read_text().strip()
        except OSError:
            token = ""
        if token:
            self.http.set_token(token)
        self.has_token = bool(token)

    def save_token(self, token: str) -> None:
        atomic_write(self.token_path, (token + "\n").encode("utf-8"), 0o600)
        self.http.set_token(token)
        self.has_token = True

    def enroll_if_needed(self) -> None:
        enroll = self.args.enroll_token
        token_file = Path(self.args.enroll_token_file) if self.args.enroll_token_file else None
        if not enroll and token_file is not None and token_file.exists():
            # 安装脚本写入的一次性注册令牌；注册成功后删除（重启时文件已不存在属正常）
            enroll = token_file.read_text().strip()
        enroll_sha = hashlib.sha256(enroll.encode()).hexdigest() if enroll else None
        if self.has_token and (not enroll or self.identity.get("enroll_token_sha") == enroll_sha):
            return
        if not enroll:
            raise SystemExit("尚未注册：首次启动需要 --enroll-token（在平台「服务器」页面生成注册令牌）")
        failures = 0
        while not self.stopping.is_set():
            try:
                resp = self.http.json("POST", f"{API_PREFIX}/enroll", {
                    "agent_id": self.identity["agent_id"], "agent_version": AGENT_VERSION,
                    "hostname": socket.gethostname()[:128]}, auth=enroll)
                break
            except ApiError as e:
                if e.transient:
                    failures += 1
                    log(f"注册暂时失败（{e}），稍后重试", "WARN")
                    self.stopping.wait(backoff_delay(failures))
                    continue
                raise SystemExit(f"注册失败：{e}（请在平台重新生成注册令牌）")
            except NetError as e:
                failures += 1
                log(f"注册请求失败（{e}），稍后重试", "WARN")
                self.stopping.wait(backoff_delay(failures))
        else:
            raise SystemExit(1)
        # 先写令牌再更新身份：只保存最后一次成功响应里的令牌（协议 5.1）
        self.save_token(resp["token"])
        if token_file is not None:
            try:
                token_file.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                log(f"删除注册令牌文件失败（{e}），请手工删除 {token_file}", "WARN")
        self.identity.update({"server_id": resp.get("server_id"), "server_name": resp.get("server_name"),
                              "server_url": self.server_url, "enroll_token_sha": enroll_sha,
                              "enrolled_at": now_iso(), "token_rotated_at": time.time()})
        write_json(self.data_dir / "agent.json", self.identity, 0o600)
        log(f"已注册：server_id={resp.get('server_id')} ({resp.get('server_name')})")

    # ---------------- 本机运行表 ----------------
    def runs_snapshot(self) -> List[Run]:
        with self.runs_lock:
            return list(self.runs.values())

    def slots_used(self) -> int:
        return sum(1 for r in self.runs_snapshot() if r.occupies_slot)

    def run_reports(self) -> List[dict]:
        out = []
        for r in self.runs_snapshot():
            rep = r.report()
            if rep:
                out.append(rep)
        return out

    def scan_runs(self) -> None:
        """重启接管：扫描 runs/*/run.json（协议第 2 节、计划 5.3）；Docker 运行再按标签扫描容器。"""
        to_start: List[Run] = []
        for d in sorted(self.runs_dir.iterdir() if self.runs_dir.exists() else []):
            meta = read_json(d / "run.json")
            if not isinstance(meta, dict) or "run_id" not in meta:
                continue
            if meta.get("state") == "done" or meta.get("discarded_done"):
                continue
            run = Run(self, d, meta)
            with self.runs_lock:
                self.runs[run.key] = run
            self.handled_total += 1
            st = run.state
            if meta.get("discarded"):
                log(f"[run {run.run_id}] 接管：已被丢弃，继续补传日志后清理")
                to_start.append(run)
                continue
            if st in ("running", "paused", "stopping"):
                if run.runtime_kind == "docker":
                    log(f"[run {run.run_id}] 接管：容器任务（{meta.get('container_id') or '待发现'}），继续监督")
                elif pid_alive(meta.get("pid"), meta.get("pid_start")):
                    log(f"[run {run.run_id}] 接管：进程 {meta.get('pid')} 仍在运行，继续监督")
                elif (d / "exit.json").exists():
                    log(f"[run {run.run_id}] 接管：进程已结束（有 exit.json），补发 finished")
                else:
                    log(f"[run {run.run_id}] 接管：进程已不存在且没有退出记录，回报 agent_lost", "WARN")
            elif st == "launching":
                # 启动过程中 Agent 退出：有 pid 按运行中接管；没有 pid 时监督循环会按 agent_lost 回报
                log(f"[run {run.run_id}] 接管：Agent 在启动进程的过程中退出，按运行中处理", "WARN")
                run.meta["state"] = "running"
                run.save()
            elif st == "preparing":
                log(f"[run {run.run_id}] 接管：准备阶段被中断，重新准备")
            to_start.append(run)
        # Docker：docker ps --filter label=crawlopilot.run_id 找运行中的容器并接管（按退出码补发 finished）
        self.discover_docker_containers()
        for run in to_start:
            if run.runtime_kind == "docker":
                cid = run.meta.get("container_id")
                if cid and run.state in ("running", "paused", "stopping", "exited") \
                        and not run.meta.get("discarded"):
                    # 补采重启期间容器产生的日志（按 docker_log_ts 游标续采）
                    self.start_docker_log_follower(run, str(cid))
            self.start_worker(run)

    def discover_docker_containers(self) -> None:
        """扫描带 crawlopilot.run_id 标签的运行中容器；匹配本机运行并记录 container_id。"""
        if not self.docker_bin_available():
            return
        try:
            cp = self._docker(["ps", "--filter", "label=crawlopilot.run_id", "--format", "{{.ID}}"],
                              timeout=10)
        except (OSError, subprocess.SubprocessError):
            return
        if cp.returncode != 0:
            return
        for cid in [x.strip() for x in (cp.stdout or "").splitlines() if x.strip()]:
            labels = self._docker_labels(cid)
            if not labels:
                continue
            try:
                key = (int(labels.get("crawlopilot.run_id")),
                       int(labels.get("crawlopilot.attempt") or 1),
                       str(labels.get("crawlopilot.worker_id") or "w0"))
            except (TypeError, ValueError):
                continue
            with self.runs_lock:
                run = self.runs.get(key)
            if run is None:
                log(f"发现带标签的容器 {cid}（run={key[0]} worker={key[2]}）但没有本机运行记录，忽略", "WARN")
                continue
            with run.lock:
                if not run.meta.get("container_id"):
                    run.meta["container_id"] = cid
                    run.meta["runtime_kind"] = "docker"
                    run.save()
                    log(f"[run {run.run_id}] 接管：按标签发现容器 {cid}")

    def _docker_labels(self, cid: str) -> Optional[dict]:
        try:
            cp = self._docker(["inspect", "--format", "{{json .Config.Labels}}", str(cid)], timeout=15)
        except (OSError, subprocess.SubprocessError):
            return None
        if cp.returncode != 0:
            return None
        raw = (cp.stdout or "").strip()
        try:
            labels = json.loads(raw) if raw else None
        except ValueError:
            return None
        return labels if isinstance(labels, dict) else None

    def start_worker(self, run: Run) -> None:
        t = threading.Thread(target=self.run_worker, args=(run,),
                             name=f"run-{run.run_id}-{run.worker_id}", daemon=True)
        run.thread = t
        t.start()

    def drop_run(self, run: Run, delete_dir: bool) -> None:
        with self.runs_lock:
            self.runs.pop(run.key, None)
        if delete_dir:
            rmtree_force(run.dir)
        self.claim_wake.set()

    # ---------------- hello / heartbeat ----------------
    @staticmethod
    def task_isolation() -> str:
        """任务进程相对 Agent 的隔离方式（如实上报，计划 5.3）。

        本版本不切换用户：venv 任务以 Agent 自身的 uid 运行，能读到 Agent 可读的文件（含节点令牌文件），
        因此恒为 single_user。将来支持以专用任务用户运行（setuid / systemd DynamicUser）时返回 dual_user。"""
        return "single_user"

    def capabilities(self) -> dict:
        runtimes = ["venv"]
        caps: Dict[str, Any] = {"runtimes": runtimes, "pythons": sorted(self.pythons, key=lambda v: tuple(
            int(x) for x in v.split("."))), "isolation": self.task_isolation(), "dual_user": self.task_isolation() == "dual_user",
            "cgroup_v2": os.path.exists("/sys/fs/cgroup/cgroup.controllers"),
            "process_groups": True, "pause": "cluster_or_sigstop", "agent_protocol": PROTOCOL_VERSION,
            "modes": ["standalone", "distributed"], "distributed": True}
        if self.python_override:
            caps["python_override"] = True
        dv = docker_version(self.docker_bin)
        if dv:
            runtimes.append("docker")
            caps["docker_version"] = dv
        return caps

    def hello(self) -> dict:
        body = {"agent_id": self.identity["agent_id"], "boot_id": self.boot_id, "agent_version": AGENT_VERSION,
                "protocol_version": PROTOCOL_VERSION, "hostname": socket.gethostname()[:128],
                **os_info(), "capabilities": self.capabilities(), "slots_total": self.slots,
                "resources": self.resources.collect(), "runs": self.run_reports()}
        resp = self.http.json("POST", f"{API_PREFIX}/hello", body)
        self.hb_seq = 0
        self.need_hello = False
        self.auth_failed = False
        self.upgrade_required = False
        log(f"hello 成功：server={resp.get('server_name')} 上报运行 {len(body['runs'])} 个")
        self.apply_control(resp)
        return resp

    def hello_until_ok(self) -> None:
        failures = 0
        while not self.stopping.is_set():
            try:
                self.hello()
                return
            except ApiError as e:
                if e.status == 401:
                    self.auth_failed = True
                    log(f"hello 被拒绝（{e}）：节点令牌无效，60 秒后重试；如持续失败请在平台重新生成注册令牌"
                        f"并用 --enroll-token 重新注册", "ERROR")
                    self.stopping.wait(AUTH_RETRY_SECONDS)
                elif e.status == 409 and e.code in ("agent_id_mismatch",):
                    raise SystemExit(f"hello 失败：{e}（需要重新注册）")
                elif e.status == 426:
                    self.upgrade_required = True
                    log(f"hello 被拒绝：{e}；请升级 Agent（release_url={e.body.get('release_url')}）。"
                        f"5 分钟后重试", "ERROR")
                    self.stopping.wait(300)
                elif e.transient:
                    failures += 1
                    self.stopping.wait(backoff_delay(failures))
                else:
                    log(f"hello 失败：{e}", "ERROR")
                    failures += 1
                    self.stopping.wait(backoff_delay(failures))
            except NetError as e:
                failures += 1
                log(f"hello 网络错误：{e}", "WARN")
                self.stopping.wait(backoff_delay(failures))

    def apply_control(self, resp: dict) -> None:
        """hello / heartbeat 的控制响应：间隔、排空、指令、kill_runs、升级要求"""
        try:
            self.heartbeat_interval = max(1, int(resp.get("heartbeat_interval_s") or self.heartbeat_interval))
            self.claim_wait = max(0, int(resp.get("claim_wait_s") if resp.get("claim_wait_s") is not None
                                         else self.claim_wait))
        except (TypeError, ValueError):
            pass
        if isinstance(resp.get("limits"), dict):
            self.limits.update({k: v for k, v in resp["limits"].items() if isinstance(v, int)})
        drain = bool(resp.get("drain"))
        if drain != self.drain:
            log("服务器排空中：停止领取新任务" if drain else "排空结束：恢复领取")
        self.drain = drain
        if resp.get("upgrade_required"):
            if not self.upgrade_required:
                log(f"控制面要求升级 Agent（最低 {resp.get('min_agent_version')}，最新 "
                    f"{resp.get('latest_agent_version')}）：停止领取，运行中的任务继续上报", "WARN")
            self.upgrade_required = True
        self.handle_commands(resp.get("commands"))
        for kr in resp.get("kill_runs") or []:
            self.handle_kill_run(kr)
        self.claim_wake.set()

    def _run_key(self, payload: dict) -> Tuple[int, int, str]:
        try:
            return (int(payload.get("run_id")), int(payload.get("attempt") or 1),
                    str(payload.get("worker_id") or "w0"))
        except (TypeError, ValueError):
            raise ValueError("invalid run key")

    def handle_commands(self, commands) -> None:
        """处理一批指令（心跳响应或 claim 响应；同一 id 只执行一次，见 handle_command）"""
        for cmd in commands or []:
            if isinstance(cmd, dict):
                self.handle_command(cmd)

    def handle_command(self, cmd: dict) -> None:
        with self.cmd_lock:
            cid = cmd.get("id")
            if cid and cid not in self.seen_cmds:
                self.seen_cmds.append(str(cid))
            self._handle_command(cmd)

    def _handle_command(self, cmd: dict) -> None:
        ctype, cid = cmd.get("type"), cmd.get("id")
        if ctype not in ("stop", "kill", "pause", "resume", "cluster") or not cid:
            log(f"不认识的指令 {cmd!r}：不确认", "WARN")
            return
        action = None
        control = ctype
        if ctype == "cluster":
            action = cmd.get("action")
            if action not in ("pause", "resume", "shutdown", "state"):
                log(f"不认识的 cluster 指令 {cmd!r}：不确认", "WARN")
                return
            control = {"pause": "pause", "resume": "resume",
                       "shutdown": "stop", "state": "cluster_state"}[action]
        try:
            key = self._run_key(cmd)
        except ValueError:
            return
        with self.runs_lock:
            run = self.runs.get(key)
        if run is None:
            log(f"指令 {cid} 指向本机没有的运行（run={key[0]} worker={key[2]}），忽略", "WARN")
            return
        handled = run.meta.setdefault("handled_cmds", [])
        if cid not in handled:
            handled.append(cid)
            del handled[:-50]
            run.save()
            log(f"[run {run.run_id} {run.worker_id}] 收到指令 "
                f"{ctype}{':' + action if action else ''}（{cid}）")
            run.control(control, grace_s=cmd.get("grace_s"), reason=cmd.get("reason"),
                        checkpoint=cmd.get("checkpoint"))
        if cid not in self.pending_acks:
            self.pending_acks.append(cid)  # 确认 = 已收到并开始执行（重复收到同一 id 幂等）

    def handle_kill_run(self, kr: dict) -> None:
        try:
            key = self._run_key(kr)
        except ValueError:
            return
        with self.runs_lock:
            run = self.runs.get(key)
        if run is None or run.meta.get("discarded"):
            return
        action = kr.get("action")
        log(f"[run {run.run_id} {run.worker_id}] 控制面不认该运行（{kr.get('reason')}）：{action}", "WARN")
        with run.lock:
            run.meta["discarded"] = True
            run.meta["discard_reason"] = kr.get("reason")
            run.save()
        if action == "cancel" and run.state in ("preparing",):
            run.cancelled.set()
            run.control("cancel")
        else:
            run.control("discard_kill")

    def heartbeat_once(self) -> None:
        self.hb_seq += 1
        with self.cmd_lock:
            acks = list(self.pending_acks)
        total = self.slots
        body = {"boot_id": self.boot_id, "seq": self.hb_seq, "resources": self.resources.collect(),
                "slots": {"total": total, "used": min(self.slots_used(), 1024)},
                "runs": self.run_reports(), "acks": acks[:1000]}
        resp = self.http.json("POST", f"{API_PREFIX}/heartbeat", body)
        self.auth_failed = False
        if not resp.get("stale"):
            with self.cmd_lock:
                self.pending_acks = [a for a in self.pending_acks if a not in acks]
        self.apply_control(resp)

    def touch_heartbeat_file(self) -> None:
        """控制面接受心跳后写本地心跳时间戳（<data-dir>/heartbeat，内容为 Unix 秒），供容器健康检查读取"""
        path = self.data_dir / HEARTBEAT_FILE
        tmp = path.with_name(f".{path.name}.tmp")
        try:
            tmp.write_text(f"{time.time():.3f}\n")
            os.replace(tmp, path)
        except OSError as e:
            log(f"写心跳文件失败（{e}）", "WARN")

    def heartbeat_loop(self) -> None:
        while not self.stopping.is_set():
            wait = self.heartbeat_interval
            try:
                if self.need_hello:
                    self.hello()
                else:
                    self.heartbeat_once()
                self.touch_heartbeat_file()
            except ApiError as e:
                if e.status == 401:
                    if not self.auth_failed:
                        log(f"心跳被拒绝（{e}）：停止领取，运行中的任务继续；每 60 s 重试", "ERROR")
                    self.auth_failed = True
                    wait = AUTH_RETRY_SECONDS
                elif e.status == 409 and e.code == "hello_required":
                    self.need_hello = True
                    wait = 0.5
                elif e.status == 426:
                    self.upgrade_required = True
                    log(f"版本过低：{e}", "ERROR")
                    wait = max(wait, 60)
                else:
                    log(f"心跳失败：{e}", "WARN")  # 不重发旧心跳，下个周期用新 seq（协议 5.3）
            except NetError as e:
                log(f"心跳网络错误：{e}", "WARN")
            except Exception as e:  # pragma: no cover - 防御
                log(f"心跳异常：{e}\n{traceback.format_exc()}", "ERROR")
            try:
                self.maybe_rotate_token()
                self.maybe_gc()
            except Exception as e:  # pragma: no cover
                log(f"维护任务异常：{e}", "WARN")
            self.stopping.wait(wait)

    def maybe_rotate_token(self) -> None:
        days = float(self.args.rotate_days or 0)
        if days <= 0 or self.auth_failed:
            return
        last = float(self.identity.get("token_rotated_at") or 0)
        if not last:
            self.identity["token_rotated_at"] = time.time()
            write_json(self.data_dir / "agent.json", self.identity, 0o600)
            return
        if time.time() - last < days * 86400:
            return
        resp = self.http.json("POST", f"{API_PREFIX}/token/rotate", {})
        self.save_token(resp["token"])  # 先原子写盘，再用新令牌
        self.identity["token_rotated_at"] = time.time()
        write_json(self.data_dir / "agent.json", self.identity, 0o600)
        log("节点令牌已轮换")

    # ---------------- 领取 ----------------
    def can_claim(self) -> bool:
        if self.stopping.is_set() or self.need_hello or self.auth_failed or self.upgrade_required or self.drain:
            return False
        if self.args.once and self.handled_total >= 1:
            return False
        return self.slots - self.slots_used() > 0

    def can_listen_commands(self) -> bool:
        """不能领新任务（槽位满 / 排空 / --once 已领过）但有运行中的任务时，仍用 claim 长轮询收指令
        （slots_free=0，控制面不会分配新任务），停止在 1~2 秒内生效；旧控制面不支持时退回只靠心跳。"""
        if not self.claim_commands:
            return False
        if self.stopping.is_set() or self.need_hello or self.auth_failed or self.upgrade_required:
            return False
        return any(r.state in ACTIVE_STATES and not r.meta.get("discarded") for r in self.runs_snapshot())

    def claim_loop(self) -> None:
        failures = 0
        while not self.stopping.is_set():
            listen_only = False
            if not self.can_claim():
                if not self.can_listen_commands():
                    self.claim_wake.wait(1.0)
                    self.claim_wake.clear()
                    continue
                listen_only = True
            holding = []
            for r in self.runs_snapshot():
                if int(r.meta.get("events_acked") or 0) < 1 and not r.meta.get("discarded"):
                    item = {"run_id": r.run_id, "attempt": r.attempt}
                    if r.distributed or r.worker_id != "w0":
                        item["worker_id"] = r.worker_id
                    holding.append(item)
            with self.cmd_lock:
                seen = list(self.seen_cmds)
            body = {"wait_s": self.claim_wait,
                    "slots_free": 0 if listen_only else max(0, self.slots - self.slots_used()),
                    "holding": holding, "want_commands": True, "seen_commands": seen}
            started = time.monotonic()
            try:
                resp = self.http.json("POST", f"{API_PREFIX}/runs/claim", body,
                                      timeout=self.claim_wait + CLAIM_EXTRA_TIMEOUT)
                failures = 0
            except ApiError as e:
                if e.status == 401:
                    self.auth_failed = True
                elif e.status == 409 and e.code == "hello_required":
                    self.need_hello = True
                elif e.status == 426:
                    self.upgrade_required = True
                    log(f"领取被拒绝：{e}（需要升级 Agent）", "ERROR")
                else:
                    failures += 1
                    log(f"领取失败：{e}", "WARN")
                    self.stopping.wait(backoff_delay(failures))
                continue
            except NetError as e:
                failures += 1
                log(f"领取网络错误：{e}", "WARN")
                self.stopping.wait(backoff_delay(failures))
                continue
            if "commands" in resp:
                self.handle_commands(resp.get("commands"))
            elif listen_only:
                # 旧控制面：claim 不下发指令，不再用 claim 收指令（指令只随心跳下发）
                self.claim_commands = False
            if resp.get("drain"):
                self.drain = True
                if listen_only and time.monotonic() - started < 1.0:
                    self.stopping.wait(1.0)  # 防御：排空时快速返回的控制面不形成忙循环
                continue
            spec = resp.get("run")
            if spec:
                # listen_only（slots_free=0）时控制面只会重发本机已领取、尚未确认的运行（响应丢失），照常接收
                self.accept_run(spec, bool(resp.get("redelivered")))

    def accept_run(self, spec: dict, redelivered: bool) -> None:
        worker_id = str(spec.get("worker_id") or "w0")
        distributed = (spec.get("mode") or "standalone") == "distributed"
        key = (int(spec["run_id"]), int(spec.get("attempt") or 1), worker_id)
        with self.runs_lock:
            if key in self.runs:
                return  # 已持有（重发），本地去重
            # 分布式本地目录以 run_id + attempt + worker_id 为键；单机保持 <run_id>-<attempt>
            dirname = f"{key[0]}-{key[1]}-{worker_id}" if distributed else f"{key[0]}-{key[1]}"
            run_dir = self.runs_dir / dirname
            if (run_dir / "run.json").exists():
                meta = read_json(run_dir / "run.json") or {}
                if meta.get("state") == "done":
                    # 同一运行的重复下发 claimed_at 不变；claimed_at 不同说明是另一条运行复用了同一 ID
                    # （例如 SQLite 删除最新一条运行后自增 ID 被复用），不能忽略，否则新运行被判失联
                    old_claimed = (meta.get("spec") or {}).get("claimed_at")
                    new_claimed = spec.get("claimed_at")
                    if not (old_claimed and new_claimed and old_claimed != new_claimed):
                        log(f"[run {key[0]} {worker_id}] 已在本机结束过，忽略重复下发", "WARN")
                        return
                    log(f"[run {key[0]} {worker_id}] 本机有同 ID 的已结束运行（领取时间不同），"
                        f"视为新运行，清理旧目录后领取", "WARN")
            rmtree_force(run_dir)
            run_dir.mkdir(parents=True)
            os.chmod(run_dir, 0o700)
            meta = {"run_id": key[0], "attempt": key[1], "worker_id": worker_id,
                    "worker_index": spec.get("worker_index", 0),
                    "spec": spec, "state": "preparing",
                    "created_at": time.time(), "event_seq": 0, "events_acked": 0, "log_offset": 0,
                    "handled_cmds": []}
            run = Run(self, run_dir, meta)
            run.save()  # 先记入本地运行表（持久化），再发 accepted（协议 6.3）
            self.runs[key] = run
            self.handled_total += 1
        log(f"[run {key[0]} {worker_id}] 领到运行 attempt={key[1]}"
            f"{'（重发）' if redelivered else ''}")
        run.add_event("accepted", {})
        self.start_worker(run)

    # ---------------- 运行工作线程 ----------------
    def run_worker(self, run: Run) -> None:
        try:
            if run.meta.get("discarded"):
                self.discard_after_kill(run)
                return
            if run.state == "preparing":
                self.prepare_and_launch(run)
            if run.state in ("running", "paused", "stopping", "launching"):
                self.supervise(run)
            if run.state == "exited" and not run.meta.get("finished_enqueued") and not run.meta.get("discarded"):
                self.emit_finished(run)
            if run.meta.get("discarded"):
                self.discard_after_kill(run)
        except Exception as e:
            log(f"[run {run.run_id}] 工作线程异常：{e}\n{traceback.format_exc()}", "ERROR")
            if run.state in ("preparing",) and not run.meta.get("finished_enqueued"):
                self.finish_env_error(run, f"Agent 内部错误: {e}")

    def finish_env_error(self, run: Run, message: str) -> None:
        run.note(f"准备失败：{message}")
        run.update(state="exited", exit={"exit_code": None})
        self.flush_logs_before_finish(run)
        run.add_event("finished", {"exit_code": None, "failure_class": "env_error",
                                   "error_message": message[:ERROR_MESSAGE_MAX], "timed_out": False,
                                   "stopped": False, "reason": None, "stats": None})
        self.claim_wake.set()

    def prepare_and_launch(self, run: Run) -> None:
        spec = run.spec
        try:
            run.check_abort()
            runtime = spec.get("runtime") or {}
            runtime_kind = runtime.get("kind") or "venv"
            if runtime_kind not in ("venv", "docker"):
                raise PrepareError(f"本 Agent 不支持运行时 {runtime_kind}（支持 venv / docker）")
            if runtime_kind == "docker" and not self.docker_bin_available():
                raise PrepareError("本机没有可用的 Docker（能力未上报），请改用 venv 运行时")
            if (spec.get("mode") or "standalone") not in ("standalone", "distributed"):
                raise PrepareError(f"本 Agent 不支持运行模式 {spec.get('mode')}")
            art = spec.get("artifact") or {}
            run.add_event("preparing", {"stage": "download", "message": f"代码包 {str(art.get('sha256'))[:12]}"})
            run.note(f"下载代码包 {art.get('sha256')}（{art.get('size')} 字节）")
            archive = self.fetch_artifact(run, art)
            run.check_abort()

            run.add_event("preparing", {"stage": "extract"})
            code_parent = run.dir / "code.tmp"
            rmtree_force(code_parent)
            rmtree_force(run.dir / "code")
            try:
                root = safe_extract(archive, code_parent, root=art.get("root") or "code",
                                    max_bytes=int(self.args.max_extract_bytes))
            except (UnsafeArchive, tarfile.TarError, OSError) as e:
                rmtree_force(code_parent)
                raise PrepareError(f"代码包解包失败: {e}")
            os.replace(root, run.dir / "code")
            rmtree_force(code_parent)
            code_dir = run.dir / "code"
            try:
                cwd = resolve_cwd(code_dir, spec.get("cwd_rel"))
            except ValueError as e:
                raise PrepareError(str(e))
            (run.dir / "stats").mkdir(exist_ok=True)
            run.check_abort()

            run.add_event("preparing", {"stage": "env"})
            if runtime_kind == "docker":
                image = self.prepare_docker_env(run, cwd, code_dir)
                run.check_abort()
                if (spec.get("checkpoint") or {}).get("enabled"):
                    run.update(checkpoint_snapshot=self.checkpoint_snapshot(run))
                self.launch_docker(run, cwd, code_dir, image)
                return
            python, venv = self.prepare_env(run, cwd, code_dir)
            run.update(python=python)
            run.check_abort()
            try:
                argv = argv_from_command(spec.get("command") or {}, python, str(run.dir), str(self.data_dir))
            except (KeyError, ValueError) as e:
                raise PrepareError(f"命令不合法: {e}")
            env = build_child_env(spec.get("env"), venv)
            if (spec.get("checkpoint") or {}).get("enabled"):
                run.update(checkpoint_snapshot=self.checkpoint_snapshot(run), runtime_kind="venv")
            self.launch(run, argv, cwd, env)
        except Aborted as a:
            reason = str(a)
            if reason == "cancel" or run.meta.get("discarded"):
                log(f"[run {run.run_id}] 准备被取消（kill_runs cancel），删除运行目录")
                self.drop_run(run, delete_dir=True)
                return
            if reason == "lease_lost":
                log(f"[run {run.run_id}] 租约已失效，放弃准备", "WARN")
                run.update(state="done", done_at=time.time())
                self.drop_run(run, delete_dir=False)
                return
            # stop 指令到达时进程尚未启动：直接以 stopped 结束
            run.note("准备阶段收到停止指令，不再启动进程")
            run.update(state="exited", exit={"exit_code": None})
            run.add_event("finished", {"exit_code": None, "stopped": True, "timed_out": False,
                                       "failure_class": None, "reason": None, "stats": None,
                                       "error_message": "准备阶段被停止"})
        except PrepareError as e:
            log(f"[run {run.run_id}] 准备失败：{e}", "WARN")
            self.finish_env_error(run, str(e))

    # ---------------- Docker 运行时（镜像三层 / 容器生命周期 / 日志 / 接管） ----------------

    def docker_bin_available(self) -> bool:
        if not self.docker_bin:
            return False
        if os.path.sep in self.docker_bin:
            return os.path.exists(self.docker_bin) and os.access(self.docker_bin, os.X_OK)
        return bool(shutil.which(self.docker_bin))

    def _docker(self, args: List[str], timeout: float = 30.0):
        """所有 Docker 命令经此（或 docker_exec）调用；测试用 --docker-bin 指向 fake docker 脚本"""
        return docker_exec(self.docker_bin, [str(a) for a in args], capture_output=True, text=True,
                           timeout=timeout, env=build_child_env(None))

    def append_log_text(self, run: Run, text: str) -> None:
        if not text:
            return
        try:
            fd = os.open(str(run.log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
            try:
                os.write(fd, text.encode("utf-8", errors="replace"))
            finally:
                os.close(fd)
        except OSError:
            pass
        self.uplink_wake.set()

    def run_docker_prep(self, run: Run, argv: List[str], timeout: float) -> int:
        """准备阶段的 Docker 命令（docker build）：输出逐行脱敏后写运行日志；可被 stop / cancel 中止"""
        shown = redact_argv(["docker", *argv])
        run.note("$ " + " ".join(shown))
        try:
            proc = docker_popen(self.docker_bin, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1, start_new_session=True,
                                env=build_child_env(None))
        except OSError as e:
            raise PrepareError(f"无法执行 Docker 命令: {e}")
        run.prep_proc = proc

        def _pump():
            try:
                for line in proc.stdout or []:
                    self.append_log_text(run, redact_for_spec(run.spec, line))
            except Exception:  # pragma: no cover - 读管道异常
                pass

        reader = threading.Thread(target=_pump, daemon=True)
        reader.start()
        start = last = time.time()
        try:
            while True:
                try:
                    rc = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    pass
                self.uplink_wake.set()
                now = time.time()
                if run.cancelled.is_set() or run.meta.get("stop_requested") or run.meta.get("lease_lost"):
                    killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    run.check_abort()
                if now - start > timeout:
                    killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise PrepareError(f"docker 命令超过 {int(timeout)} 秒未完成")
                if now - last >= PREPARING_REFRESH_S:
                    last = now
                    run.add_event("preparing", {"stage": "env", "message": "构建 Docker 依赖层中"})
        finally:
            run.prep_proc = None
            reader.join(timeout=5)
        return rc

    def touch_docker_env(self, env_key: str) -> None:
        try:
            self.docker_env_dir.mkdir(parents=True, exist_ok=True)
            used = self.docker_env_dir / f"{env_key}.used"
            used.touch()
            os.utime(used, None)
        except OSError:
            pass

    def prepare_docker_env(self, run: Run, project_dir: Path, code_dir: Path) -> str:
        """依赖层镜像 crawlopilot/env:<env_key>：FROM runner + pip install -r requirements -c constraints。

        env_key 算法与 venv 一致（platform / python / crawlo / extras / requirements 摘要）；
        命中缓存（docker image inspect 成功）直接复用，否则在本机构建并缓存。"""
        runtime = run.spec.get("runtime") or {}
        extras = runtime_extras(runtime)
        crawlo_pin = runtime.get("crawlo_version")
        py = str(runtime.get("python") or DOCKER_DEFAULT_PYTHON)
        minor = ".".join(py.split(".")[:2])
        runner = runner_image(runtime)
        req = None
        for cand in (project_dir / "requirements.txt", code_dir / "requirements.txt"):
            if cand.is_file():
                req = cand
                break
        req_digest = runtime.get("requirements_digest") or (
            hashlib.sha256(req.read_bytes()).hexdigest() if req else "none")
        key_src = {"platform": f"docker-{sys.platform}-{platform.machine()}", "python": minor,
                   "crawlo": crawlo_pin or "latest", "extras": sorted(extras),
                   "requirements": req_digest}
        env_key = compute_env_key(key_src)
        image_tag = docker_env_image(env_key)
        run.update(env_key=env_key, docker_image=image_tag, docker_runner_image=runner)
        try:
            self.docker_env_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise PrepareError(f"无法创建 Docker 环境缓存目录: {e}")
        with self._lock_for(self._docker_locks, self._docker_guard, env_key):
            lock_fd = os.open(str(self.docker_env_dir / f"{env_key}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        run.check_abort()
                        time.sleep(0.5)
                try:
                    hit = self._docker(["image", "inspect", image_tag], timeout=30)
                except (OSError, subprocess.SubprocessError):
                    hit = None
                if hit is not None and hit.returncode == 0:
                    self.touch_docker_env(env_key)
                    run.note(f"Docker 运行环境命中缓存 {env_key}（{image_tag}）")
                    return image_tag
                context = self.docker_env_dir / f".build-{env_key}-{uuid.uuid4().hex[:6]}"
                try:
                    context.mkdir(parents=True, exist_ok=False)
                    (context / "requirements.txt").write_bytes(req.read_bytes() if req else b"")
                    cons_text = f"crawlo=={crawlo_pin}\n" if crawlo_pin else ""
                    (context / "constraints.txt").write_text(cons_text, encoding="utf-8")
                    dockerfile = (
                        f"FROM {runner}\n"
                        "USER root\n"
                        "COPY requirements.txt /tmp/requirements.txt\n"
                        "COPY constraints.txt /tmp/constraints.txt\n"
                        "RUN pip install --no-cache-dir --disable-pip-version-check "
                        "-r /tmp/requirements.txt -c /tmp/constraints.txt\n"
                        "USER crawlo\n"
                        f"WORKDIR {DOCKER_CONTAINER_RUN_DIR}\n"
                    )
                    (context / "Dockerfile").write_text(dockerfile, encoding="utf-8")
                    run.note(f"构建 Docker 依赖层 {env_key}：{json.dumps(key_src, ensure_ascii=False)}")
                    rc = self.run_docker_prep(
                        run, ["build", "-t", image_tag, "-f", str(context / "Dockerfile"), str(context)],
                        float(self.args.pip_timeout))
                    if rc != 0:
                        raise PrepareError(
                            f"Docker 依赖层构建失败（退出码 {rc}）：\n{tail_text(run.log_path, 2500)}")
                except (OSError, subprocess.SubprocessError) as e:
                    raise PrepareError(f"Docker 依赖层构建失败: {e}")
                finally:
                    if context.exists():
                        rmtree_force(context)
                self.touch_docker_env(env_key)
                run.note(f"Docker 运行环境就绪 {env_key}（{image_tag}）")
                return image_tag
            finally:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)

    def write_container_env_file(self, run: Run, env: Dict[str, str]) -> Path:
        path = run.dir / "container.env"
        lines = []
        for key in sorted(env):
            value = str(env[key])
            if "\n" in value or "\r" in value:
                raise PrepareError(f"Docker 环境变量 {key} 的值不能包含换行")
            lines.append(f"{key}={value}\n")
        atomic_write(path, "".join(lines).encode("utf-8"), 0o600)
        return path

    def launch_docker(self, run: Run, cwd: Path, code_dir: Path, image_tag: str) -> None:
        spec = run.spec
        runtime = spec.get("runtime") or {}
        extras = runtime_extras(runtime)
        browser = browser_required(extras)
        limits = spec.get("limits") or {}
        container_argv = argv_from_command(spec.get("command") or {}, DOCKER_PYTHON,
                                           DOCKER_CONTAINER_RUN_DIR, DOCKER_CONTAINER_DATA_DIR)
        cwd_rel = (spec.get("cwd_rel") or "").strip().strip("/")
        container_cwd = DOCKER_CONTAINER_CODE_DIR + (f"/{cwd_rel}" if cwd_rel else "")
        env = build_docker_env(spec.get("env"))
        env_file = self.write_container_env_file(run, env)
        try:
            (run.dir / "tmp").mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        checkpoint_root = None
        if (spec.get("checkpoint") or {}).get("enabled"):
            checkpoint_root = self.data_dir / "checkpoints"
            try:
                checkpoint_root.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise PrepareError(f"无法创建检查点目录: {e}")
        pids_limit = int(limits.get("pids_limit") or self.docker_pids_limit)
        uid = gid = None
        if hasattr(os, "getuid") and os.getuid() != 0:
            uid, gid = os.getuid(), os.getgid()
        name = f"crawlopilot-{run.run_id}-{run.attempt}-{run.worker_id}"
        try:
            args = docker_run_argv(
                name=name, image=image_tag, run_id=run.run_id, attempt=run.attempt,
                worker_id=run.worker_id, env_file=env_file, code_dir=code_dir, run_dir=run.dir,
                container_cwd=container_cwd, container_argv=container_argv, limits=limits,
                browser=browser, checkpoint_root=checkpoint_root, pids_limit=pids_limit,
                shm_size=str(limits.get("shm_size") or self.docker_shm_size), uid=uid, gid=gid,
            )
        except (KeyError, ValueError) as e:
            raise PrepareError(f"命令不合法: {e}")
        shown = redact_argv(["docker", *args])
        run.update(state="launching", argv=shown, runtime_kind="docker", docker_image=image_tag)
        run.note(f"启动容器：{' '.join(shown)}（工作目录 {container_cwd}）")
        try:
            cp = self._docker(args, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            raise PrepareError(f"无法启动 Docker 容器: {e}")
        if cp.returncode != 0:
            out = redact_for_spec(spec, ((cp.stdout or "") + (cp.stderr or "")).strip())
            self.append_log_text(run, (out + "\n") if out else "")
            try:
                self._docker(["rm", "-f", name], timeout=20)
            except Exception:
                pass
            raise PrepareError(f"Docker 启动容器失败（退出码 {cp.returncode}）：{out[-1200:]}")
        cid = (cp.stdout or "").strip().splitlines()[0].strip() if (cp.stdout or "").strip() else ""
        if not cid:
            raise PrepareError("Docker 没有返回容器 ID")
        run.update(state="running", container_id=cid, launched_at=time.time(),
                   paused_total=0.0, paused_since=None, pid=None)
        self.start_docker_log_follower(run, cid)
        run.add_event("started", {"container_id": cid, "argv": shown})
        log(f"[run {run.run_id} {run.worker_id}] 已启动容器 {cid[:12]}（{image_tag}）")

    def start_docker_log_follower(self, run: Run, cid: str) -> None:
        if getattr(run, "docker_log_thread", None) is not None and run.docker_log_thread.is_alive():
            return
        t = threading.Thread(target=self.docker_log_follower, args=(run, cid),
                             name=f"docker-logs-{run.run_id}-{run.worker_id}", daemon=True)
        run.docker_log_thread = t
        t.start()

    def docker_log_follower(self, run: Run, cid: str) -> None:
        """docker logs --follow --timestamps 采集到 output.log（脱敏）；游标 docker_log_ts 支持重启续采"""
        cursor = str(run.meta.get("docker_log_ts") or "") or None
        argv = docker_logs_argv(cid, since=cursor)
        try:
            proc = docker_popen(self.docker_bin, argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1, start_new_session=True,
                                env=build_child_env(None))
        except OSError as e:
            log(f"[run {run.run_id}] 启动 docker logs 失败: {e}", "WARN")
            return
        run.docker_log_proc = proc
        last_save = 0.0
        try:
            for line in proc.stdout or []:
                raw = line.rstrip("\n")
                m = re.match(r"^(\d{4}-\d{2}-\d{2}T\S+)(?:\s(.*))?$", raw)
                if m:
                    ts, text = m.group(1), m.group(2) or ""
                else:
                    ts, text = "", raw
                if cursor and ts and ts <= cursor:
                    continue
                if ts:
                    cursor = ts
                    if time.time() - last_save >= 0.5:
                        with run.lock:
                            run.meta["docker_log_ts"] = ts
                            run.save()
                        last_save = time.time()
                self.append_log_text(run, redact_for_spec(run.spec, text) + "\n")
            proc.wait()
        except Exception as e:  # pragma: no cover - 管道异常
            log(f"[run {run.run_id}] 采集 docker logs 异常: {e}", "WARN")
        finally:
            if cursor:
                with run.lock:
                    run.meta["docker_log_ts"] = cursor
                    run.save()
            run.docker_log_proc = None

    def wait_docker_logs(self, run: Run, timeout: float = 3.0) -> None:
        t = getattr(run, "docker_log_thread", None)
        proc = getattr(run, "docker_log_proc", None)
        if t is not None and t.is_alive():
            t.join(timeout)
            if t.is_alive() and proc is not None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                t.join(1.0)

    def remove_container(self, run: Run) -> None:
        cid = run.meta.get("container_id")
        if not cid:
            return
        try:
            self._docker(["rm", "-f", str(cid)], timeout=20)
        except Exception:
            pass

    # ---------------- 检查点目录检测 ----------------

    def checkpoint_base(self, run: Run) -> Optional[Path]:
        info = run.spec.get("checkpoint") or {}
        rel = info.get("dir")
        if not info.get("enabled") or not rel:
            return None
        try:
            base = (self.data_dir / str(rel)).resolve()
            root = self.data_dir.resolve()
            if base != root and not str(base).startswith(str(root) + os.sep):
                return None
            return base
        except OSError:
            return None

    def checkpoint_snapshot(self, run: Run) -> Dict[str, list]:
        base = self.checkpoint_base(run)
        out: Dict[str, list] = {}
        if base is None or not base.is_dir():
            return out
        for p in base.rglob("*"):
            try:
                if not p.is_file():
                    continue
                st = p.stat()
                out[str(p.relative_to(base))] = [int(st.st_mtime_ns), int(st.st_size)]
            except OSError:
                continue
        return out

    def checkpoint_changed(self, run: Run) -> bool:
        if not (run.spec.get("checkpoint") or {}).get("enabled"):
            return False
        before = run.meta.get("checkpoint_snapshot")
        if not isinstance(before, dict):
            before = {}
        after = self.checkpoint_snapshot(run)
        return any(k not in before or before.get(k) != v for k, v in after.items())

    def launch(self, run: Run, argv: List[str], cwd: Path, env: Dict[str, str]) -> None:
        shown = redact_argv(argv)
        run.update(state="launching", argv=shown)
        run.note(f"启动：{' '.join(shown)}（工作目录 {cwd}）")
        out = os.open(str(run.log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        try:
            proc = subprocess.Popen(
                [sys.executable, "-I", "-c", WRAPPER_CODE, str(run.dir), "--", *argv],
                cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                start_new_session=True, close_fds=True,
            )
        except OSError as e:
            os.close(out)
            raise PrepareError(f"无法启动包装进程: {e}")
        os.close(out)
        run.proc = proc
        run.update(state="running", pid=proc.pid, pid_start=proc_start_token(proc.pid),
                   launched_at=time.time(), paused_total=0.0, paused_since=None, runtime_kind="venv")
        run.add_event("started", {"pid": proc.pid, "argv": shown})
        log(f"[run {run.run_id} {run.worker_id}] 已启动 pid={proc.pid}")

    def poll_exit_docker(self, run: Run) -> Optional[dict]:
        cid = run.meta.get("container_id")
        if not cid:
            return {"exit_code": None, "lost": True, "finished_at": time.time()}
        try:
            cp = self._docker(["inspect", "--format", "{{.State.Running}} {{.State.ExitCode}}", str(cid)],
                              timeout=15)
        except (OSError, subprocess.SubprocessError):
            return None  # Docker 暂时不可达：下轮再查
        if cp.returncode != 0:
            if run.meta.get("kill_sent_at"):
                return {"exit_code": None, "lost": True, "finished_at": time.time()}
            return {"exit_code": None, "lost": True, "finished_at": time.time()}
        parts = (cp.stdout or "").strip().split()
        if not parts:
            return None
        running = parts[0].lower() == "true"
        if running:
            return None
        code = None
        if len(parts) > 1:
            try:
                code = int(parts[1])
            except ValueError:
                code = None
        return {"exit_code": code, "signal": None, "finished_at": time.time(), "container_id": str(cid)}

    def poll_exit(self, run: Run) -> Optional[dict]:
        if run.runtime_kind == "docker":
            return self.poll_exit_docker(run)
        exit_file = run.dir / "exit.json"
        if run.proc is not None:
            rc = run.proc.poll()
            if rc is None:
                return None
            rec = read_json(exit_file)
            if isinstance(rec, dict) and "exit_code" in rec:
                return rec
            return {"exit_code": rc, "signal": -rc if rc < 0 else None, "finished_at": time.time(),
                    "wrapper": True}
        rec = read_json(exit_file)
        if isinstance(rec, dict) and "exit_code" in rec:
            return rec
        # 接管的进程不是本进程的子进程：每轮用 kill(pid, 0) 探测，每 10 s 再核对一次启动时间（防 PID 复用）
        pid = run.meta.get("pid")
        alive = False
        if pid:
            try:
                os.kill(int(pid), 0)
                alive = True
            except ProcessLookupError:
                alive = False
            except PermissionError:
                alive = True
        if alive and time.time() - run.last_token_check < 10:
            return None
        run.last_token_check = time.time()
        if alive and pid_alive(pid, run.meta.get("pid_start")):
            return None
        time.sleep(0.3)  # 包装进程先写 exit.json 再退出；再看一次
        rec = read_json(exit_file)
        if isinstance(rec, dict) and "exit_code" in rec:
            return rec
        if run.meta.get("kill_sent_at"):
            # Agent 已整组 SIGKILL（包装进程也被杀，没有 exit.json），之后 Agent 重启
            return {"exit_code": -signal.SIGKILL, "signal": int(signal.SIGKILL), "finished_at": time.time()}
        return {"exit_code": None, "lost": True, "finished_at": time.time()}

    def supervise(self, run: Run) -> None:
        """监督：退出检测、本地超时、stop / kill / pause / resume、SIGTERM → 宽限 → SIGKILL"""
        limits = run.spec.get("limits") or {}
        timeout_s = int(limits.get("timeout_s") or 0)
        stop_grace = max(1, int(limits.get("stop_grace_s") or 30))
        pgid = run.meta.get("pid")
        while True:
            rec = self.poll_exit(run)
            if rec is not None:
                break
            now = time.time()
            while run.controls:
                action, kw = run.controls.popleft()
                self.apply_run_control(run, action, kw, now, stop_grace)
            if run.meta.get("discarded") and not run.meta.get("kill_sent_at"):
                self.apply_run_control(run, "discard_kill", {}, now, stop_grace)
            # 本地超时（暂停时长不计入）
            if timeout_s > 0 and not run.meta.get("timed_out") and run.meta.get("launched_at"):
                paused = float(run.meta.get("paused_total") or 0)
                if run.meta.get("paused_since"):
                    paused += now - float(run.meta["paused_since"])
                if now - float(run.meta["launched_at"]) - paused >= timeout_s:
                    if run.runtime_kind == "docker":
                        run.note(f"运行超过 {timeout_s} 秒，docker stop -t {stop_grace}（超时后 docker kill）")
                        log(f"[run {run.run_id}] 超时，终止容器")
                    else:
                        run.note(f"运行超过 {timeout_s} 秒，发送 SIGTERM（{stop_grace} 秒后强制结束）")
                        log(f"[run {run.run_id}] 超时，终止进程组")
                    run.update(timed_out=True)
                    self.begin_terminate(run, stop_grace, now)
            # 宽限期满 → SIGKILL
            deadline = run.meta.get("kill_deadline")
            if deadline and not run.meta.get("kill_sent_at") and now >= float(deadline):
                run.note("宽限期已到，发送 SIGKILL")
                if run.runtime_kind == "docker":
                    cid = run.meta.get("container_id")
                    if cid:
                        try:
                            self._docker(["kill", str(cid)], timeout=15)
                        except (OSError, subprocess.SubprocessError):
                            pass
                    log(f"[run {run.run_id}] 宽限期满，docker kill")
                else:
                    killpg(pgid, signal.SIGKILL)
                run.update(kill_sent_at=now)
            run.wake.wait(0.2)
            run.wake.clear()
        self.on_exit(run, rec)

    def _docker_stop_sync(self, run: Run, cid: str, grace: int) -> None:
        """docker stop -t <grace>（Docker 自己会在宽限期满后 SIGKILL；调用方另有 deadline 兜底）"""
        try:
            self._docker(["stop", "-t", str(max(0, int(grace))), str(cid)],
                         timeout=max(5, int(grace)) + 15)
        except (OSError, subprocess.SubprocessError):
            pass

    def begin_terminate(self, run: Run, grace: int, now: float, sig: int = signal.SIGTERM) -> None:
        if run.meta.get("term_sent_at"):
            return
        if run.runtime_kind == "docker":
            cid = run.meta.get("container_id")
            deadline = now + max(0, int(grace))
            if not cid:
                run.update(term_sent_at=now, kill_deadline=deadline, state="stopping")
                return
            if run.state == "paused":
                try:
                    self._docker(["unpause", str(cid)], timeout=15)
                except (OSError, subprocess.SubprocessError):
                    pass
            if sig == signal.SIGINT:
                try:
                    self._docker(["kill", "-s", "INT", str(cid)], timeout=15)
                except (OSError, subprocess.SubprocessError) as e:
                    run.note(f"docker kill -s INT 失败: {e}")
                run.update(term_sent_at=now, kill_deadline=deadline, state="stopping")
            else:
                # docker stop -t <grace>（阻塞到容器退出或 grace 到期）；supervise 的 deadline 兜底 docker kill
                run.update(term_sent_at=now, kill_deadline=deadline, state="stopping")
                self._docker_stop_sync(run, str(cid), int(grace))
            return
        pgid = run.meta.get("pid")
        killpg(pgid, sig)
        if run.state == "paused":
            killpg(pgid, signal.SIGCONT)  # 暂停中的进程要先恢复才能处理信号
        run.update(term_sent_at=now, kill_deadline=now + max(0, int(grace)), state="stopping")

    def cluster_argv(self, run: Run, action: str, python: Optional[str] = None) -> Optional[List[str]]:
        """构造 `crawlo cluster <action> <project> <spider> --redis-url <url>` 的参数。返回 None 表示信息不全。"""
        cluster = run.spec.get("cluster") or {}
        project = cluster.get("project_name") or run.spec.get("project_name")
        spider = cluster.get("spider") or run.spec.get("spider")
        redis_url = cluster.get("redis_url")
        if not project or not spider or not redis_url:
            return None
        exe = python or run.meta.get("python") or self.python_override
        if not exe:
            try:
                exe = self.pick_base_python(None)
            except Exception:
                return None
        return [exe, "-m", "crawlo.cli", "cluster", action, str(project), str(spider),
                "--redis-url", str(redis_url)]

    def run_cluster_cli(self, run: Run, action: str, timeout: float = 30.0) -> bool:
        """执行短命的 cluster 控制命令（pause / resume / shutdown / state）；日志中的 Redis 密码脱敏。"""
        argv = self.cluster_argv(run, action)
        if not argv:
            run.note(f"缺少集群信息，无法执行 cluster {action}")
            return False
        shown = redact_argv(argv)
        run.note(f"$ {' '.join(shown)}")
        exe = argv[0]
        venv_dir = None
        try:
            pth = Path(exe)
            if pth.parent.name == "bin" and pth.parent.parent.is_dir():
                venv_dir = pth.parent.parent
        except OSError:
            venv_dir = None
        env = build_child_env(run.spec.get("env"), venv_dir)
        cwd = run.dir / "code"
        try:
            if not cwd.is_dir():
                cwd = run.dir
            else:
                cwd = resolve_cwd(cwd, run.spec.get("cwd_rel"))
        except ValueError:
            cwd = run.dir
        try:
            proc = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True,
                                  timeout=timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            run.note(f"cluster {action} 执行失败: {redact_for_spec(run.spec, str(e))}")
            return False
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if output:
            run.note(f"cluster {action} 输出: {redact_for_spec(run.spec, output)[:2000]}")
        ok = proc.returncode == 0
        if not ok:
            run.note(f"cluster {action} 失败（退出码 {proc.returncode}）")
        return ok

    def apply_run_control(self, run: Run, action: str, kw: dict, now: float, default_grace: int) -> None:
        pgid = run.meta.get("pid")
        if action == "cluster_state":
            self.run_cluster_cli(run, "state")
        elif action == "stop":
            grace = kw.get("grace_s")
            grace = int(grace) if isinstance(grace, (int, float)) else default_grace
            checkpoint = bool(kw.get("checkpoint")) or kw.get("signal") == "SIGINT"
            run.update(stopped=True)
            if checkpoint:
                run.update(checkpoint_requested=True)
            if run.distributed:
                run.note("收到停止指令：先向集群发送 shutdown")
                self.run_cluster_cli(run, "shutdown")
            if run.runtime_kind == "docker":
                if checkpoint:
                    run.note(f"收到停止并保留断点指令，向容器发送 SIGINT（{grace} 秒后强制结束）")
                    self.begin_terminate(run, grace, now, sig=signal.SIGINT)
                else:
                    run.note(f"收到停止指令，docker stop -t {grace}（超时后 docker kill）")
                    self.begin_terminate(run, grace, now)
            elif checkpoint:
                run.note(f"收到停止并保留断点指令，发送 SIGINT（{grace} 秒后强制结束）")
                self.begin_terminate(run, grace, now, sig=signal.SIGINT)
            else:
                run.note(f"收到停止指令，发送 SIGTERM（{grace} 秒后强制结束）")
                self.begin_terminate(run, grace, now)
        elif action in ("kill", "discard_kill"):
            if action == "kill":
                run.update(stopped=True)
            if run.runtime_kind == "docker":
                cid = run.meta.get("container_id")
                run.note("收到强制结束指令，发送 SIGKILL" if action == "kill" else "控制面不认该运行，发送 SIGKILL")
                if cid:
                    try:
                        self._docker(["kill", str(cid)], timeout=15)
                    except (OSError, subprocess.SubprocessError):
                        pass
            else:
                run.note("收到强制结束指令，发送 SIGKILL" if action == "kill" else "控制面不认该运行，发送 SIGKILL")
                killpg(pgid, signal.SIGKILL)
            run.update(kill_sent_at=now, state="stopping")
        elif action == "pause":
            if run.state != "running" or run.meta.get("term_sent_at"):
                return
            if run.runtime_kind == "docker":
                cid = run.meta.get("container_id")
                if cid:
                    try:
                        cp = self._docker(["pause", str(cid)], timeout=15)
                    except (OSError, subprocess.SubprocessError):
                        cp = None
                    if cp is not None and cp.returncode == 0:
                        run.update(state="paused", paused_since=now)
                        run.note("已暂停（docker pause）")
                        run.add_event("paused", {})
            elif run.distributed:
                if self.run_cluster_cli(run, "pause") and run.state == "running" and not run.meta.get("term_sent_at"):
                    run.update(state="paused", paused_since=now)
                    run.note("已暂停（cluster pause）")
                    run.add_event("paused", {})
            elif killpg(pgid, signal.SIGSTOP):
                # 单机暂停：进程组 SIGSTOP（协议「暂停语义」：超时冻结、心跳报 paused、上限由控制面下发 stop）
                run.update(state="paused", paused_since=now)
                run.note("已暂停（SIGSTOP）")
                run.add_event("paused", {})
        elif action == "resume":
            if run.state != "paused":
                return
            if run.runtime_kind == "docker":
                cid = run.meta.get("container_id")
                if cid:
                    try:
                        cp = self._docker(["unpause", str(cid)], timeout=15)
                    except (OSError, subprocess.SubprocessError):
                        cp = None
                    if cp is not None and cp.returncode == 0:
                        total = float(run.meta.get("paused_total") or 0) + (
                            now - float(run.meta.get("paused_since") or now))
                        run.update(state="running", paused_since=None, paused_total=total)
                        run.note("已恢复（docker unpause）")
                        run.add_event("resumed", {})
            elif run.distributed:
                if self.run_cluster_cli(run, "resume") and run.state == "paused":
                    total = float(run.meta.get("paused_total") or 0) + (
                        now - float(run.meta.get("paused_since") or now))
                    run.update(state="running", paused_since=None, paused_total=total)
                    run.note("已恢复（cluster resume）")
                    run.add_event("resumed", {})
            else:
                killpg(pgid, signal.SIGCONT)
                total = float(run.meta.get("paused_total") or 0) + (now - float(run.meta.get("paused_since") or now))
                run.update(state="running", paused_since=None, paused_total=total)
                run.note("已恢复（SIGCONT）")
                run.add_event("resumed", {})

    def on_exit(self, run: Run, rec: dict) -> None:
        if run.state == "paused":
            run.update(paused_since=None)
        run.update(state="exited", exit=rec)
        log(f"[run {run.run_id}] 进程结束：{rec}")
        if run.runtime_kind == "docker":
            self.wait_docker_logs(run)
        if run.meta.get("discarded"):
            return
        self.emit_finished(run)
        if run.runtime_kind == "docker":
            self.remove_container(run)

    def flush_logs_before_finish(self, run: Run) -> None:
        deadline = time.time() + LOG_FLUSH_BEFORE_FINISH_S
        self.uplink_wake.set()
        while time.time() < deadline and not self.stopping.is_set():
            if run.meta.get("log_done") or run.meta.get("lease_lost") or run.meta.get("logs_lost"):
                return
            if int(run.meta.get("log_offset") or 0) >= file_size(run.log_path):
                return
            self.uplink_wake.set()
            time.sleep(0.1)

    def emit_finished(self, run: Run) -> None:
        rec = run.meta.get("exit") or {}
        exit_code = rec.get("exit_code")
        timed_out = bool(run.meta.get("timed_out"))
        stopped = bool(run.meta.get("stopped"))
        failure_class = None
        error_message = rec.get("error")
        if rec.get("lost"):
            failure_class = "agent_lost"
            error_message = "Agent 重启时任务进程已不存在，且没有退出记录（exit.json）"
        elif timed_out:
            failure_class = "timeout"
            error_message = f"运行超过 {int((run.spec.get('limits') or {}).get('timeout_s') or 0)} 秒，已终止"
        if exit_code not in (0, None) and not error_message and not stopped:
            error_message = f"进程退出码 {exit_code}；日志末尾：\n{tail_text(run.log_path, 1500)}"
        if exit_code is not None and exit_code < 0:
            run.note(f"进程被信号 {-exit_code} 结束")
        has_checkpoint = False
        if (run.spec.get("checkpoint") or {}).get("enabled"):
            try:
                has_checkpoint = bool(self.checkpoint_changed(run))
            except Exception:
                has_checkpoint = False
            if has_checkpoint:
                run.note("检查点目录有本次运行产生或更新的文件，结束事件标记 has_checkpoint=true")
        self.flush_logs_before_finish(run)
        record = read_latest_stats(run.dir / "stats")
        data = {"exit_code": exit_code, "reason": stats_reason(record), "stats": record,
                "failure_class": failure_class, "timed_out": timed_out, "stopped": stopped,
                "has_checkpoint": has_checkpoint,
                "error_message": (error_message or None) and str(error_message)[:ERROR_MESSAGE_MAX]}
        run.add_event("finished", data)
        self.claim_wake.set()

    def discard_after_kill(self, run: Run) -> None:
        """kill_runs kill：SIGKILL 进程组 / 容器；尽力把剩余日志传完；不再发事件；从本地运行表删除"""
        if run.state in ("running", "paused", "stopping", "launching") and not run.meta.get("kill_sent_at"):
            if run.runtime_kind == "docker":
                cid = run.meta.get("container_id")
                if cid:
                    try:
                        self._docker(["kill", str(cid)], timeout=15)
                    except (OSError, subprocess.SubprocessError):
                        pass
                self.wait_docker_logs(run)
            else:
                killpg(run.meta.get("pid"), signal.SIGKILL)
            run.update(kill_sent_at=time.time())
        if run.runtime_kind == "docker":
            self.wait_docker_logs(run)
        deadline = time.time() + LOG_FLUSH_BEFORE_FINISH_S
        while time.time() < deadline and not self.stopping.is_set():
            if (run.meta.get("log_done") or run.meta.get("logs_lost")
                    or int(run.meta.get("log_offset") or 0) >= file_size(run.log_path)):
                break
            self.uplink_wake.set()
            time.sleep(0.2)
        run.update(state="done", done_at=time.time())
        if run.runtime_kind == "docker":
            self.remove_container(run)
        self.drop_run(run, delete_dir=True)

    # ---------------- 代码包 ----------------
    def _lock_for(self, table: Dict[str, threading.Lock], guard: threading.Lock, key: str) -> threading.Lock:
        with guard:
            return table.setdefault(key, threading.Lock())

    def fetch_artifact(self, run: Run, art: dict) -> Path:
        sha = str(art.get("sha256") or "")
        if not _SHA256_RE.match(sha):
            raise PrepareError(f"代码包摘要不合法: {sha!r}")
        final = self.art_dir / f"{sha}.tar.gz"
        with self._lock_for(self._art_locks, self._art_guard, sha):
            if final.exists():
                os.utime(final, None)  # LRU
                run.note("代码包命中本机缓存")
                return final
            digest = None
            for attempt in (1, 2):
                part = self.art_dir / f"{sha}.part"
                self.download(run, art, part)
                digest = tar_stream_sha256(part)
                if digest == sha:
                    os.replace(part, final)
                    fsync_dir(self.art_dir)
                    return final
                run.note(f"代码包校验失败（第 {attempt} 次）：期望 {sha}，实际 {digest}；删除后重新下载")
                try:
                    part.unlink()
                except OSError:
                    pass
            raise PrepareError(f"代码包 sha256 校验失败：期望 {sha}，实际 {digest}（解压后 tar 流）")

    def download(self, run: Run, art: dict, part: Path) -> None:
        sha = art["sha256"]
        url = art.get("url") or f"{API_PREFIX}/artifacts/{sha}"
        if url.startswith("http"):
            # 只允许相对路径或同一控制面地址，防止把令牌发到别处
            if not url.startswith(self.server_url + "/"):
                raise PrepareError("代码包地址不属于控制面")
        max_bytes = int(self.args.max_download_bytes)
        failures = 0
        while True:
            run.check_abort()
            have = file_size(part)
            headers = {"Accept": "application/gzip"}
            if have > 0:
                headers["Range"] = f"bytes={have}-"
                headers["If-Range"] = f'"{sha}"'
            try:
                resp = self.http.open("GET", url, headers=headers, timeout=REQUEST_TIMEOUT)
            except ApiError as e:
                if e.status == 416:
                    try:
                        part.unlink()
                    except OSError:
                        pass
                    continue
                if e.status in (404, 410):
                    raise PrepareError(f"代码包不可用（{e.status} {e.code}）")
                if e.status == 401:
                    self.auth_failed = True
                if e.transient or e.status == 401:
                    failures += 1
                    if failures > 8:
                        raise PrepareError(f"代码包下载失败: {e}")
                    self.stopping.wait(backoff_delay(failures))
                    continue
                raise PrepareError(f"代码包下载失败: {e}")
            except NetError as e:
                failures += 1
                if failures > 8:
                    raise PrepareError(f"代码包下载失败: {e}")
                self.stopping.wait(backoff_delay(failures))
                continue
            try:
                status = resp.status
                mode = "ab" if (status == 206 and have > 0) else "wb"
                written = have if mode == "ab" else 0
                with open(part, mode) as f:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > max_bytes:
                            raise PrepareError(f"代码包超过 {max_bytes} 字节")
                        f.write(chunk)
                return
            except (OSError, socket.timeout) as e:
                failures += 1
                if failures > 8:
                    raise PrepareError(f"代码包下载中断: {e}")
                log(f"[run {run.run_id}] 代码包下载中断（{e}），续传", "WARN")
                self.stopping.wait(backoff_delay(failures))
            finally:
                resp.close()

    # ---------------- 运行环境 ----------------
    def run_prep_cmd(self, run: Run, argv: List[str], timeout: float, env: Optional[dict] = None) -> int:
        """准备阶段的子进程（venv、pip）：输出写进运行日志；可被 stop / cancel 中止；长时间运行时补发 preparing"""
        run.note("$ " + " ".join(argv))
        out = os.open(str(run.log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                    start_new_session=True, env=env or build_child_env(None))
        finally:
            os.close(out)
        run.prep_proc = proc
        start = last = time.time()
        try:
            while True:
                try:
                    rc = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    pass
                self.uplink_wake.set()
                now = time.time()
                if run.cancelled.is_set() or run.meta.get("stop_requested") or run.meta.get("lease_lost"):
                    killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    run.check_abort()
                if now - start > timeout:
                    killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise PrepareError(f"{os.path.basename(argv[0])} 超过 {int(timeout)} 秒未完成")
                if now - last >= PREPARING_REFRESH_S:
                    last = now
                    run.add_event("preparing", {"stage": "env", "message": "安装依赖中"})
        finally:
            run.prep_proc = None
        return rc

    def pick_base_python(self, want: Optional[str]) -> str:
        if self.args.base_python:
            return self.args.base_python
        if want:
            parts = str(want).split(".")
            minor = ".".join(parts[:2])
            if minor in self.pythons:
                return self.pythons[minor]
            raise PrepareError(f"本机没有 Python {want}（可用：{', '.join(sorted(self.pythons)) or '无'}）")
        if not self.pythons:
            raise PrepareError("本机没有可用的 Python >= 3.10")
        best = max(self.pythons, key=lambda v: tuple(int(x) for x in v.split(".")))
        return self.pythons[best]

    def prepare_env(self, run: Run, project_dir: Path, code_dir: Path) -> Tuple[str, Optional[Path]]:
        spec = run.spec
        runtime = spec.get("runtime") or {}
        want_py = runtime.get("python")
        crawlo_pin = runtime.get("crawlo_version")
        kind = (spec.get("command") or {}).get("kind")
        if self.python_override:
            # 测试 / 预置环境：直接用指定解释器，不建 venv、不装包
            exe = self.python_override
            res = probe_python(exe)
            if not res:
                raise PrepareError(f"指定的解释器不可用: {exe}")
            ver = res[1]
            if want_py and ".".join(str(x) for x in ver[:2]) != ".".join(str(want_py).split(".")[:2]):
                raise PrepareError(f"运行要求 Python {want_py}，指定的解释器是 {ver[0]}.{ver[1]}")
            if kind == "crawlo":
                try:
                    out = subprocess.run([exe, "-c", "import crawlo;print(getattr(crawlo,'__version__',''))"],
                                         capture_output=True, text=True, timeout=60,
                                         env=build_child_env(None), cwd=str(project_dir))
                except (OSError, subprocess.SubprocessError) as e:
                    raise PrepareError(f"检查 crawlo 失败: {e}")
                if out.returncode != 0:
                    raise PrepareError(f"指定的解释器没有安装 crawlo: {out.stderr.strip()[-500:]}")
                have = out.stdout.strip()
                if crawlo_pin and have != crawlo_pin:
                    raise PrepareError(f"运行钉住 crawlo=={crawlo_pin}，指定的解释器里是 {have}")
                run.note(f"使用指定解释器 {exe}（Python {'.'.join(map(str, ver))}，crawlo {have}）")
            run.update(env_key=None)
            return exe, None

        base = self.pick_base_python(want_py)
        res = probe_python(base)
        if not res:
            raise PrepareError(f"基础解释器不可用: {base}")
        ver = res[1]
        req = None
        for cand in (project_dir / "requirements.txt", code_dir / "requirements.txt"):
            if cand.is_file():
                req = cand
                break
        req_digest = runtime.get("requirements_digest") or (
            hashlib.sha256(req.read_bytes()).hexdigest() if req else "none")
        req_mentions_crawlo = bool(req and re.search(r"(?im)^\s*crawlo\b", req.read_text(errors="replace")))
        extras = runtime_extras(runtime)
        crawlo_spec = crawlo_requirement(crawlo_pin, extras, self.args.crawlo_spec or "crawlo",
                                         req_mentions_crawlo)
        key_src = {"platform": f"{sys.platform}-{platform.machine()}", "python": f"{ver[0]}.{ver[1]}",
                   "crawlo": crawlo_pin or (self.args.crawlo_spec or "unpinned"),
                   "extras": sorted(set(extras)), "requirements": req_digest}
        env_key = compute_env_key(key_src)
        final = self.venv_dir / env_key
        marker = final / ".crawlo-env.json"
        run.update(env_key=env_key)
        with self._lock_for(self._venv_locks, self._venv_guard, env_key):
            lock_fd = os.open(str(self.venv_dir / f"{env_key}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        run.check_abort()
                        time.sleep(0.5)
                if marker.is_file():
                    self.touch_venv(env_key)
                    run.note(f"运行环境命中缓存 {env_key}")
                    return str(final / "bin" / "python"), final
                tmp = self.venv_dir / f".build-{env_key}-{uuid.uuid4().hex[:6]}"
                try:
                    run.note(f"构建运行环境 {env_key}：{json.dumps(key_src, ensure_ascii=False)}")
                    rc = self.run_prep_cmd(run, [base, "-m", "venv", str(tmp)], 600)
                    if rc != 0:
                        raise PrepareError(f"创建 venv 失败（退出码 {rc}）：{tail_text(run.log_path, 1500)}")
                    py = tmp / "bin" / "python"
                    pip = [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
                    if self.args.pip_index_url:
                        pip += ["-i", self.args.pip_index_url]
                    if crawlo_pin:
                        cons = tmp / "constraints.txt"
                        cons.write_text(f"crawlo=={crawlo_pin}\n")
                        pip += ["-c", str(cons)]  # 约束文件钉住 crawlo，requirements 不能把它改掉
                    if crawlo_spec:
                        pip.append(crawlo_spec)
                    if req:
                        pip += ["-r", str(req)]
                    pip_env = build_child_env({k: v for k, v in os.environ.items() if k.startswith("PIP_")})
                    rc = self.run_prep_cmd(run, pip, float(self.args.pip_timeout), env=pip_env)
                    if rc != 0:
                        raise PrepareError(f"依赖安装失败（pip 退出码 {rc}）：\n{tail_text(run.log_path, 2500)}")
                    if kind == "crawlo":
                        chk = subprocess.run([str(py), "-c", "import crawlo"], capture_output=True, text=True,
                                             timeout=120, env=build_child_env(None))
                        if chk.returncode != 0:
                            raise PrepareError(f"环境里无法 import crawlo：{chk.stderr.strip()[-800:]}")
                    size = dir_size(tmp)
                    write_json(tmp / ".crawlo-env.json", {"key": env_key, "source": key_src, "size": size,
                                                          "built_at": now_iso()})
                    make_read_only(tmp)
                    if final.exists():
                        rmtree_force(final)
                    os.rename(tmp, final)
                    fsync_dir(self.venv_dir)
                    self.touch_venv(env_key)
                    run.note(f"运行环境就绪 {env_key}（{size // 1024 // 1024} MiB）")
                    return str(final / "bin" / "python"), final
                except (OSError, subprocess.SubprocessError) as e:
                    raise PrepareError(f"准备运行环境失败: {e}")
                finally:
                    if tmp.exists():
                        rmtree_force(tmp)
            finally:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)

    def touch_venv(self, env_key: str) -> None:
        used = self.venv_dir / f"{env_key}.used"
        try:
            used.touch()
            os.utime(used, None)
        except OSError:
            pass

    # ---------------- 上行：事件与日志 ----------------
    def uplink_loop(self) -> None:
        while not self.stopping.is_set():
            busy = False
            for run in self.runs_snapshot():
                if time.time() < run.next_uplink_at:
                    continue
                try:
                    busy |= self.flush_events(run)
                    busy |= self.upload_logs(run)
                    run.uplink_failures = 0
                    self.check_done(run)
                except NetError as e:
                    run.uplink_failures += 1
                    run.next_uplink_at = time.time() + backoff_delay(run.uplink_failures)
                    log(f"[run {run.run_id}] 上报失败：{e}", "WARN")
                except ApiError as e:
                    run.uplink_failures += 1
                    run.next_uplink_at = time.time() + (AUTH_RETRY_SECONDS if e.status == 401
                                                        else backoff_delay(run.uplink_failures))
                    if e.status == 401:
                        self.auth_failed = True
                    log(f"[run {run.run_id}] 上报失败：{e}", "WARN")
                except Exception as e:  # pragma: no cover
                    log(f"[run {run.run_id}] 上报异常：{e}\n{traceback.format_exc()}", "ERROR")
                    run.next_uplink_at = time.time() + 5
            if self.stopping.is_set():
                break
            if not busy:
                self.uplink_wake.wait(1.0)
                self.uplink_wake.clear()

    def flush_events(self, run: Run) -> bool:
        """按 seq 串行发送未确认事件（同一运行同一时间只有一个请求在途）。返回是否发送了内容"""
        if run.meta.get("lease_lost") or run.meta.get("discarded"):
            return False
        pending = run.pending_events()
        if not pending:
            return False
        batch = pending[:EVENTS_PER_REQUEST]
        body = {"attempt": run.attempt, "events": batch}
        if run.distributed or run.worker_id != "w0":
            body["worker_id"] = run.worker_id
        try:
            resp = self.http.json("POST", f"{API_PREFIX}/runs/{run.run_id}/events", body)
        except ApiError as e:
            if e.status == 409 and e.code == "lease_lost":
                log(f"[run {run.run_id}] 租约已失效（run_status={e.body.get('run_status')}）：停止事件上报", "WARN")
                run.update(lease_lost=True, lease_status=e.body.get("run_status"))
                self.claim_wake.set()
                return False
            if e.transient or e.status == 401:
                raise
            # 其余 4xx 属于实现缺陷：记录并停止该运行的事件上报，避免死循环
            log(f"[run {run.run_id}] 事件被拒绝（{e}）：停止该运行的事件上报", "ERROR")
            run.update(lease_lost=True, lease_status=f"rejected:{e.status}")
            return False
        acked = int(run.meta.get("events_acked") or 0)
        for item in resp.get("results") or []:
            try:
                acked = max(acked, int(item.get("seq")))
            except (TypeError, ValueError):
                pass
        run.update(events_acked=acked, run_status=resp.get("run_status"))
        if len(pending) > len(batch):
            return True
        return False

    def upload_logs(self, run: Run, max_chunks: int = 8) -> bool:
        """按字节 offset 上传 output.log（协议 8.4）：重叠由服务端跳过，空洞按 expected_offset 回退重传"""
        if run.meta.get("log_done") or run.meta.get("logs_lost"):
            return False
        path = run.log_path
        size = file_size(path)
        offset = int(run.meta.get("log_offset") or 0)
        if offset >= size:
            return False
        limit = max(1024, min(run.chunk_limit, int(self.limits.get("log_chunk_max_bytes") or LOG_CHUNK_BYTES)))
        sent = 0
        with open(path, "rb") as f:
            while sent < max_chunks:
                offset = int(run.meta.get("log_offset") or 0)
                if offset >= size:
                    break
                f.seek(offset)
                chunk = f.read(min(limit, size - offset))
                if not chunk:
                    break
                worker_q = f"&worker_id={run.worker_id}" if (run.distributed or run.worker_id != "w0") else ""
                try:
                    resp = self.http.open(
                        "PUT", f"{API_PREFIX}/runs/{run.run_id}/logs?attempt={run.attempt}{worker_q}&offset={offset}",
                        data=chunk, headers={"Content-Type": "application/octet-stream"})
                    try:
                        body = json.loads(resp.read().decode("utf-8") or "{}")
                    finally:
                        resp.close()
                except ApiError as e:
                    if e.status == 409 and e.code == "log_offset_mismatch":
                        expected = int(e.body.get("expected_offset") or 0)
                        log(f"[run {run.run_id}] 日志 offset 不一致：服务端已收 {expected}，本地 {offset}，从 {expected} 重传",
                            "WARN")
                        run.update(log_offset=min(expected, size))
                        sent += 1
                        continue
                    if e.status == 413:
                        run.chunk_limit = max(1024, int(e.body.get("max_bytes") or len(chunk) // 2))
                        limit = run.chunk_limit
                        continue
                    if e.status == 409:
                        log(f"[run {run.run_id}] 日志被拒绝（{e.code}）：停止上传", "WARN")
                        run.update(logs_lost=True)
                        return False
                    if e.transient or e.status == 401:
                        raise
                    log(f"[run {run.run_id}] 日志被拒绝（{e}）：停止上传", "ERROR")
                    run.update(logs_lost=True)
                    return False
                nxt = int(body.get("next_offset") or 0)
                run.update(log_offset=max(nxt, 0))
                sent += 1
                if body.get("truncated"):
                    log(f"[run {run.run_id}] 日志已超过单任务上限，停止上传")
                    run.update(log_done=True)
                    return False
        return int(run.meta.get("log_offset") or 0) < size

    def check_done(self, run: Run) -> None:
        if run.state != "exited" or run.meta.get("discarded"):
            return
        if not run.meta.get("finished_enqueued") and not run.meta.get("lease_lost"):
            return
        events_done = run.meta.get("lease_lost") or int(run.meta.get("events_acked") or 0) >= int(
            run.meta.get("event_seq") or 0)
        logs_done = (run.meta.get("log_done") or run.meta.get("logs_lost")
                     or int(run.meta.get("log_offset") or 0) >= file_size(run.log_path))
        if events_done and logs_done:
            run.update(state="done", done_at=time.time())
            log(f"[run {run.run_id}] 事件与日志已全部确认（run_status={run.meta.get('run_status')}）")
            self.drop_run(run, delete_dir=False)

    # ---------------- 回收 ----------------
    def maybe_gc(self, force: bool = False) -> None:
        if not force and time.time() - self._last_gc < float(self.args.gc_interval):
            return
        self._last_gc = time.time()
        self.gc()

    def gc(self) -> None:
        now = time.time()
        retain = float(self.args.retain_hours) * 3600
        active = {r.key for r in self.runs_snapshot()}
        for d in list(self.runs_dir.iterdir()) if self.runs_dir.exists() else []:
            meta = read_json(d / "run.json")
            if isinstance(meta, dict) and (int(meta.get("run_id", -1)), int(meta.get("attempt", -1))) in active:
                continue
            if isinstance(meta, dict) and meta.get("state") == "done":
                if now - float(meta.get("done_at") or 0) >= retain:
                    rmtree_force(d)
            elif not isinstance(meta, dict):
                try:
                    if now - d.stat().st_mtime >= retain:
                        rmtree_force(d)
                except OSError:
                    pass
        in_use_art = set()
        in_use_env = set()
        for r in self.runs_snapshot():
            in_use_art.add(str((r.spec.get("artifact") or {}).get("sha256")))
            if r.meta.get("env_key"):
                in_use_env.add(r.meta["env_key"])
        items = []
        for p in self.art_dir.glob("*.tar.gz"):
            sha = p.name[:-7]
            try:
                st = p.stat()
            except OSError:
                continue
            items.append((st.st_mtime, st.st_size, "artifact", sha, p))
        for p in self.art_dir.glob("*.part"):
            try:
                if now - p.stat().st_mtime > 86400:
                    p.unlink()
            except OSError:
                pass
        for p in self.venv_dir.iterdir() if self.venv_dir.exists() else []:
            if not p.is_dir() or p.name.startswith("."):
                if p.name.startswith(".build-") and p.is_dir():
                    try:
                        if now - p.stat().st_mtime > 86400:
                            rmtree_force(p)
                    except OSError:
                        pass
                continue
            marker = read_json(p / ".crawlo-env.json") or {}
            used = self.venv_dir / f"{p.name}.used"
            try:
                last = used.stat().st_mtime
            except OSError:
                last = 0
            items.append((last, int(marker.get("size") or 0), "venv", p.name, p))
        cap = int(self.args.cache_max_bytes)
        total = sum(i[1] for i in items)

        def low_disk() -> bool:
            try:
                du = shutil.disk_usage(self.data_dir)
                return du.total > 0 and 100.0 * du.free / du.total < float(self.args.min_free_percent)
            except OSError:
                return False

        for last, size, kind, key, path in sorted(items):
            if total <= cap and not low_disk():
                break
            if (kind == "artifact" and key in in_use_art) or (kind == "venv" and key in in_use_env):
                continue
            log(f"回收{'代码包' if kind == 'artifact' else '运行环境'} {key}（{size} 字节）")
            if kind == "artifact":
                with self._lock_for(self._art_locks, self._art_guard, key):
                    try:
                        path.unlink()
                    except OSError:
                        pass
            else:
                with self._lock_for(self._venv_locks, self._venv_guard, key):
                    rmtree_force(path)
                    for suffix in (".used",):
                        try:
                            (self.venv_dir / f"{key}{suffix}").unlink()
                        except OSError:
                            pass
            total -= size
        self.gc_docker_images(now)

    def gc_docker_images(self, now: Optional[float] = None) -> None:
        """Docker 依赖层镜像按 LRU 回收：只保留最近使用的 docker_image_keep 个，活跃运行在用的不删。"""
        keep = max(1, int(self.docker_image_keep or 5))
        if not self.docker_bin_available():
            return
        prefix = f"{DOCKER_ENV_PREFIX}:"
        try:
            cp = self._docker(["images", "--format", "{{.Repository}}:{{.Tag}}"], timeout=15)
        except (OSError, subprocess.SubprocessError):
            return
        if cp.returncode != 0:
            return
        tags = sorted({line.strip() for line in (cp.stdout or "").splitlines()
                       if line.strip().startswith(prefix)})
        if len(tags) <= keep:
            return
        in_use = {r.meta.get("docker_image") for r in self.runs_snapshot() if r.meta.get("docker_image")}
        entries = []
        for tag in tags:
            key = tag[len(prefix):]
            used = self.docker_env_dir / f"{key}.used"
            try:
                last = used.stat().st_mtime
            except OSError:
                last = 0.0
            entries.append((last, tag, key))
        entries.sort()
        excess = len(entries) - keep
        for _last, tag, key in entries:
            if excess <= 0:
                break
            if tag in in_use:
                continue
            log(f"回收 Docker 依赖层镜像 {tag}")
            try:
                res = self._docker(["rmi", tag], timeout=30)
            except (OSError, subprocess.SubprocessError):
                continue
            if res.returncode not in (0, 1):
                continue
            for name in (f"{key}.used", f"{key}.lock"):
                try:
                    (self.docker_env_dir / name).unlink()
                except OSError:
                    pass
            excess -= 1

    # ---------------- 主流程 ----------------
    def run_forever(self) -> int:
        self.setup_dirs()
        self.acquire_instance_lock()
        self.load_identity()
        log(f"CrawloPilot Agent v{AGENT_VERSION}（协议 v{PROTOCOL_VERSION}）启动：server={self.server_url} "
            f"data_dir={self.data_dir} slots={self.slots} agent_id={self.identity['agent_id']}")
        self.pythons = discover_pythons([p for p in (self.args.base_python, self.python_override) if p])
        log(f"可用 Python：{self.pythons or '无'}")
        self.enroll_if_needed()
        if self.args.enroll_only:
            log("--enroll-only：已注册，退出（之后以守护进程启动时首次 hello 会消耗注册令牌）")
            return 0
        if self.stopping.is_set():
            return 0
        self.scan_runs()
        threading.Thread(target=self.uplink_loop, name="uplink", daemon=True).start()
        self.hello_until_ok()
        if self.stopping.is_set():
            return 0
        self.maybe_gc(force=True)
        threading.Thread(target=self.heartbeat_loop, name="heartbeat", daemon=True).start()
        threading.Thread(target=self.claim_loop, name="claim", daemon=True).start()
        while not self.stopping.is_set():
            if self.args.once and self.handled_total >= 1 and not self.runs_snapshot():
                log("--once：任务已处理完，退出")
                try:
                    self.heartbeat_once()  # 让控制面看到最终的运行列表
                except (ApiError, NetError):
                    pass
                break
            self.stopping.wait(0.5)
        self.stopping.set()
        self.claim_wake.set()
        self.uplink_wake.set()
        return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=f"CrawloPilot Agent v{AGENT_VERSION}（协议 /api/agent/v1）")
    p.add_argument("--server", required=True, help="控制面根地址，如 https://pilot.example.com")
    p.add_argument("--enroll-token", default=None, help="注册令牌 cpe_...（首次启动或重新注册时）")
    p.add_argument("--enroll-token-file", default=None, help="从文件读注册令牌（避免出现在进程列表里）")
    p.add_argument("--data-dir", "--state-dir", dest="data_dir",
                   default=os.environ.get("CRAWLO_AGENT_DATA_DIR", DEFAULT_DATA_DIR),
                   help="状态目录（令牌、缓存、运行目录）；--state-dir 为别名，供一键安装脚本使用")
    p.add_argument("--slots", type=int, default=int(os.environ.get("CRAWLO_AGENT_SLOTS", "2")),
                   help="并发运行数上限（默认 2）")
    p.add_argument("--insecure", action="store_true", help="允许以 http 连接非回环地址（仅开发环境）")
    p.add_argument("--ca-file", default=None, help="自定义 CA 证书（PEM）")
    p.add_argument("--once", action="store_true", help="处理完一个任务后退出（测试用）")
    p.add_argument("--enroll-only", action="store_true", help="只注册（保存节点令牌）后退出，用于安装脚本")
    p.add_argument("--python", default=None,
                   help="直接用这个解释器运行任务，不建 venv、不装包（测试 / 预置环境；也可用环境变量 CRAWLO_AGENT_PYTHON）")
    p.add_argument("--base-python", default=None, help="建 venv 用的基础解释器（默认取本机最高的 Python >= 3.10）")
    p.add_argument("--pip-index-url", default=os.environ.get("CRAWLO_AGENT_PIP_INDEX_URL") or None)
    p.add_argument("--crawlo-spec", default=None, help="未钉住 crawlo 版本时安装的规格（默认 crawlo）")
    p.add_argument("--pip-timeout", type=float, default=1800)
    p.add_argument("--retain-hours", type=float, default=24, help="终态运行目录保留时长（小时）")
    p.add_argument("--cache-max-bytes", type=int, default=10 * 1024 ** 3, help="代码包 + venv 缓存上限")
    p.add_argument("--min-free-percent", type=float, default=10.0, help="磁盘空闲低于该比例时回收缓存")
    p.add_argument("--gc-interval", type=float, default=600)
    p.add_argument("--max-download-bytes", type=int, default=1024 ** 3)
    p.add_argument("--max-extract-bytes", type=int, default=2 * 1024 ** 3)
    p.add_argument("--rotate-days", type=float, default=30, help="节点令牌轮换周期（天，0 = 不自动轮换）")
    p.add_argument("--docker-bin", default=os.environ.get("CRAWLO_AGENT_DOCKER_BIN") or "docker",
                   help="docker 可执行文件（默认 docker；测试可指向 fake 脚本）")
    p.add_argument("--docker-pids-limit", type=int, default=512, help="容器 --pids-limit（默认 512）")
    p.add_argument("--docker-shm-size", default="1g", help="浏览器变体容器 --shm-size（默认 1g）")
    p.add_argument("--docker-image-keep", type=int, default=5, help="保留的 Docker 依赖层镜像数（LRU）")
    p.add_argument("--version", action="version", version=AGENT_VERSION)
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    if sys.version_info[:2] < MIN_PYTHON:
        print(f"需要 Python >= {MIN_PYTHON[0]}.{MIN_PYTHON[1]}", file=sys.stderr)
        return 2
    if os.name != "posix":
        print("Agent v1 只支持 POSIX（Linux / macOS）", file=sys.stderr)
        return 2
    args = parse_args(argv)
    try:
        agent = Agent(args)
    except ValueError as e:
        print(f"参数错误：{e}", file=sys.stderr)
        return 2

    def _stop(signum, _frame):
        log(f"收到信号 {signum}：退出守护进程（运行中的任务不受影响，下次启动接管）")
        agent.stopping.set()
        agent.claim_wake.set()
        agent.uplink_wake.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    os.umask(0o027)
    return agent.run_forever()


if __name__ == "__main__":
    sys.exit(main())

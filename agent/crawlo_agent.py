#!/usr/bin/env python3
"""
CrawloPilot Agent - 节点执行代理

运行在目标服务器上，主动连接 CrawloPilot 管理服务器：
- 注册（token）→ 获得 node_id
- 每 30 秒心跳
- 无任务时按 --poll-interval（默认 5 秒）轮询领取待执行任务
- 下载爬虫代码 → 本地执行 → 增量回报日志 → 回报终态/指标
- 运行命令：python -m crawlo.cli run <spider>（cwd 为含 crawlo.cfg 的项目根），
  入口文件是其他脚本时 python <entry_file>
- 超时：读任务环境变量 CRAWLOPILOT_TASK_TIMEOUT（秒，0 不限），到时 SIGTERM → 宽限 → SIGKILL，回报 timeout

用法:
    python crawlo_agent.py --server http://管理服务器:18000 --token <注册令牌>

仅依赖 Python 标准库，可在任意 Linux/macOS/Windows 服务器直接运行。
"""

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict

AGENT_VERSION = "0.2.0"
DEFAULT_SERVER = os.environ.get("CRAWLOPILOT_AGENT_SERVER", "http://127.0.0.1:18000")
PIP_INDEX = os.environ.get("PIP_INDEX_URL", "https://pypi.tuna.tsinghua.edu.cn/simple")

# venv 模板缓存目录（按 crawlo 版本，一次安装多任务复用）
_TEMPLATE_VENV_DIR = Path(os.environ.get(
    "CRAWLO_AGENT_TEMPLATE_VENV", str(Path.home() / ".crawlo-agent" / "template_venv")))
# A7：协议版本号（递增整数，每次 agent↔控制面 API 协议变更时递增）
PROTOCOL_VERSION = 1
_CODE_CACHE_DIR = Path(os.environ.get(
    "CRAWLO_AGENT_CODE_CACHE", str(Path.home() / ".crawlo-agent" / "code-cache")))

# 控制面经任务环境变量下发的超时（秒，0 = 不限）；与后端 task_service.AGENT_TIMEOUT_ENV 一致
TASK_TIMEOUT_ENV = "CRAWLOPILOT_TASK_TIMEOUT"
# 超时 / 停止时 SIGTERM 后等待退出的宽限秒数
STOP_GRACE_SECONDS = 10
# 停止指令检查间隔（秒）：无输出时也能在 2 秒内生效
STOP_CHECK_INTERVAL = 1.5
# 增量上报日志的间隔（秒）
LOG_UPLOAD_INTERVAL = 2.0
# 终态回报时附带完整日志的上限（超过则只依赖增量上报）
REPORT_FULL_LOG_MAX_BYTES = 10 * 1024 * 1024


def log(msg: str):
    print(f"[crawlo-agent {time.strftime('%H:%M:%S')}] {msg}", flush=True)


class AgentClient:
    def __init__(self, server: str, token: str, poll_interval: int = 5, max_workers: int = 2):
        self.server = server.rstrip("/")
        self.token = token
        self.node_id = None
        self.poll_interval = poll_interval
        self.max_workers = max_workers
        # task_id -> {"thread": Thread, "proc": Popen|None, "workspace": Path}
        self._running_tasks: Dict[str, dict] = {}
        self._lock = threading.Lock()

    # ============ HTTP 工具 ============

    def _request(self, method: str, path: str, body: dict = None, timeout: int = 30):
        url = f"{self.server}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail", str(e))
            except Exception:
                detail = str(e)
            raise RuntimeError(f"HTTP {e.code}: {detail}")

    def _download(self, path: str, dest: Path):
        url = f"{self.server}{path}"
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            with open(dest, "wb") as f:
                shutil.copyfileobj(resp, f)

    # ============ 注册与心跳 ============

    def register(self) -> bool:
        info = {
            "token": self.token,
            "hostname": platform.node(),
            "os_type": platform.system(),
            "os_version": platform.release(),
            "cpu_cores": os.cpu_count() or 0,
            "agent_version": AGENT_VERSION,
            "protocol_version": PROTOCOL_VERSION,
        }
        try:
            res = self._request("POST", "/api/v1/nodes/agent/register", info, timeout=30)
            self.node_id = res.get("node_id")
            self.poll_interval = res.get("task_poll_interval") or self.poll_interval
            log(f"注册成功 node_id={self.node_id}")
            return True
        except Exception as e:
            log(f"注册失败: {e}")
            return False

    def heartbeat_once(self):
        if not self.node_id:
            return
        try:
            self._request(
                "POST",
                "/api/v1/nodes/agent/heartbeat",
                {"node_id": self.node_id, "token": self.token},
                timeout=15,
            )
        except Exception as e:
            log(f"心跳失败: {e}")

    def _heartbeat_loop(self):
        while True:
            self.heartbeat_once()
            time.sleep(30)

    # ============ 任务执行 ============

    def poll_task(self):
        try:
            res = self._request(
                "GET",
                f"/api/v1/nodes/agent/tasks?node_id={self.node_id}",
                timeout=35,
            )
            return res.get("task")
        except Exception as e:
            log(f"领取任务失败: {e}")
            return None

    def _task_status(self, task_id):
        try:
            res = self._request(
                "GET",
                f"/api/v1/nodes/agent/tasks/{task_id}/status"
                f"?node_id={self.node_id}",
                timeout=15,
            )
            return res.get("stop_requested", False)
        except Exception:
            return False

    def _upload_logs(self, task_id, text: str) -> bool:
        """上报一段新增日志（服务端追加写）。成功返回 True；失败时调用方不推进偏移，下次重发。"""
        if not text:
            return True
        try:
            self._request(
                "POST",
                f"/api/v1/nodes/agent/tasks/{task_id}/logs",
                {"node_id": self.node_id, "logs": text},
                timeout=15,
            )
            return True
        except Exception as e:
            log(f"日志上报失败: {e}")
            return False

    def _report(self, task_id, status, pages, items, errors, logs_text, error_message=None):
        try:
            self._request(
                "POST",
                f"/api/v1/nodes/agent/tasks/{task_id}/report",
                {
                    "node_id": self.node_id,
                    "status": status,
                    "pages_crawled": pages,
                    "items_scraped": items,
                    "errors_count": errors,
                    "error_message": error_message,
                    "logs": logs_text,
                },
                timeout=30,
            )
            log(f"任务 {task_id} 回报: {status}")
        except Exception as e:
            log(f"任务回报失败: {e}")

    def execute_task(self, task):
        task_id = task["task_id"]
        spider_name = task.get("spider_name") or ""
        entry_file = task.get("entry_file") or ""
        log(f"开始执行任务 {task_id}: {spider_name}")

        workspace = Path(tempfile.mkdtemp(prefix=f"crawlo-agent-{task_id}-"))
        # 注册到运行中任务表（供停止指令查找）
        with self._lock:
            self._running_tasks[task_id] = {"proc": None, "workspace": workspace}
        code_archive = workspace / "code.tar.gz"

        try:
            # 1. 下载代码（支持摘要缓存：同代码任务免下载，直接复用缓存副本）
            code_digest = task.get("code_digest")
            cache_hit = False
            if code_digest:
                cache_dir = _CODE_CACHE_DIR / code_digest
                if cache_dir.is_dir():
                    try:
                        shutil.copytree(str(cache_dir), str(workspace / "code"), symlinks=True)
                        cache_hit = True
                        log(f"代码缓存命中（digest={code_digest}），跳过下载")
                    except Exception as e:
                        log(f"缓存复制失败，回退下载: {e}")

            if not cache_hit:
                self._download(
                    f"/api/v1/nodes/agent/tasks/{task_id}/code"
                    f"?node_id={self.node_id}",
                    code_archive,
                )
                with tarfile.open(code_archive, "r:gz") as tar:
                    # 安全校验：拒绝路径穿越（.. / 绝对路径 / 符号链接逃逸），
                    # 所有 Python 版本统一手工校验，避免 3.10/3.11 fallback 漏洞
                    for member in tar.getmembers():
                        name = member.name.replace("\\", "/")
                        if name.startswith("/") or ".." in name.split("/"):
                            raise ValueError(f"代码包包含非法路径: {member.name}")
                        if member.issym() or member.islnk():
                            raise ValueError(f"代码包包含链接文件: {member.name}")
                    try:
                        tar.extractall(workspace, filter="data")
                    except TypeError:
                        # Python < 3.12 无 filter 参数：已手工校验成员，安全调用
                        tar.extractall(workspace)

                # 写入缓存（下次同 digest 任务可复用）
                if code_digest:
                    cache_dir = _CODE_CACHE_DIR / code_digest
                    cache_dir.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.copytree(str(workspace / "code"), str(cache_dir), symlinks=True)
                        log(f"代码已缓存（digest={code_digest}）")
                    except Exception:
                        pass  # 缓存写入失败不影响任务执行
            code_dir = workspace / "code"
            log(f"代码已下载: {code_dir}")

            # 2. 隔离环境：venv 内装 crawlo 与项目依赖，避免多爬虫互相污染
            #    安装阶段也响应停止指令（每步前检查 stop_requested）
            if self._task_status(task_id):
                log(f"任务 {task_id} 在准备阶段收到停止指令")
                self._report(task_id, "cancelled", 0, 0, 0, "")
                return
            venv_python = self._create_venv(workspace)
            if self._task_status(task_id):
                log(f"任务 {task_id} 在准备阶段收到停止指令")
                self._report(task_id, "cancelled", 0, 0, 0, "")
                return
            self._ensure_crawlo(venv_python)
            if self._task_status(task_id):
                log(f"任务 {task_id} 在准备阶段收到停止指令")
                self._report(task_id, "cancelled", 0, 0, 0, "")
                return
            if self._task_status(task_id):
                log(f"任务 {task_id} 在准备阶段收到停止指令")
                self._report(task_id, "cancelled", 0, 0, 0, "")
                return
            self._install_requirements(code_dir, venv_python)

            # 3. 构建启动命令（与后端 crawlo_command 一致）
            task_env = task.get("env") or {}
            if not isinstance(task_env, dict):
                task_env = {}
            task_env = {str(k): str(v) for k, v in task_env.items() if k and v is not None}
            timeout = _parse_timeout(task.get("timeout_seconds"), task_env.pop(TASK_TIMEOUT_ENV, None))
            run_args, run_cwd = plan_run(
                code_dir, venv_python, spider_name, entry_file, task.get("args") or "")

            env = os.environ.copy()
            env.update({
                "TASK_ID": str(task_id),
                "SPIDER_NAME": spider_name,
                "PYTHONUNBUFFERED": "1",
                "PYTHONIOENCODING": "utf-8",
            })
            env.update(task_env)

            # 4. 子进程输出重定向到文件，主循环 tail 文件：读输出不会阻塞停止检查（N2）
            log_path = workspace / "task.log"
            log_file = open(log_path, "wb")
            try:
                proc = subprocess.Popen(
                    run_args,
                    cwd=str(run_cwd),
                    env=env,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=(os.name != "nt"),
                )
            finally:
                log_file.close()
            log(f"任务 {task_id} 启动: {' '.join(run_args)} (cwd={run_cwd}, timeout={timeout or '不限'})")
            with self._lock:
                if task_id in self._running_tasks:
                    self._running_tasks[task_id]["proc"] = proc

            outcome = self._watch_process(task_id, proc, log_path, timeout)

            logs_text = _read_text(log_path)
            report_logs = logs_text if len(logs_text.encode("utf-8")) <= REPORT_FULL_LOG_MAX_BYTES else None
            metrics = parse_metrics(logs_text)
            pages, items, errors = metrics["pages"], metrics["items"], metrics["errors"]
            if outcome == "cancelled":
                self._report(task_id, "cancelled", pages, items, errors, report_logs)
                return
            if outcome == "timeout":
                self._report(task_id, "timeout", pages, items, errors, report_logs,
                             f"任务超时 ({timeout}s)")
                return

            ok, reason = judge_result(proc.returncode, metrics)
            self._report(task_id, "success" if ok else "failed", pages, items, errors,
                         report_logs, reason)

        except Exception as e:
            log(f"任务 {task_id} 执行异常: {e}")
            self._report(task_id, "failed", 0, 0, 0, "", str(e))
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
            with self._lock:
                self._running_tasks.pop(task_id, None)

    def _watch_process(self, task_id, proc, log_path: Path, timeout) -> str:
        """等待子进程结束，期间增量上报日志、检查停止指令与超时。

        返回 "exited" / "cancelled" / "timeout"。
        """
        offset = 0          # 已成功上报到的字节偏移（只发新增的完整行）
        started = time.time()
        last_upload = 0.0
        last_stop_check = 0.0
        outcome = "exited"

        while proc.poll() is None:
            now = time.time()
            if now - last_upload >= LOG_UPLOAD_INTERVAL:
                offset = self._flush_new_logs(task_id, log_path, offset)
                last_upload = now
            if now - last_stop_check >= STOP_CHECK_INTERVAL:
                last_stop_check = now
                if self._task_status(task_id):
                    log(f"任务 {task_id} 收到停止指令")
                    _terminate(proc)
                    outcome = "cancelled"
                    break
            if timeout and now - started >= timeout:
                log(f"任务 {task_id} 超时（{timeout}s），终止")
                _terminate(proc)
                outcome = "timeout"
                break
            time.sleep(0.5)

        self._flush_new_logs(task_id, log_path, offset, final=True)
        return outcome

    def _flush_new_logs(self, task_id, log_path: Path, offset: int, final: bool = False) -> int:
        """读取 offset 之后的新增内容并上报；只发完整行（final 时连同末尾半行）。返回新偏移。"""
        try:
            with open(log_path, "rb") as f:
                f.seek(offset)
                data = f.read()
        except OSError:
            return offset
        if not data:
            return offset
        if not final:
            cut = data.rfind(b"\n")
            if cut < 0:
                return offset
            data = data[:cut + 1]
        if self._upload_logs(task_id, data.decode("utf-8", errors="replace")):
            return offset + len(data)
        return offset

    def _ensure_template_venv(self) -> Path:
        """确保模板 venv 存在且含 crawlo（一次性创建，后续任务复制即可）。

        缓存目录：~/.crawlo-agent/template_venv/（可由 CRAWLO_AGENT_TEMPLATE_VENV 覆盖）
        重建触发：目录不存在、或模板内 import crawlo 失败（版本升级场景）。
        """
        if os.environ.get("CRAWLO_AGENT_SKIP_CRAWLO_INSTALL", "").lower() in ("1", "true", "yes"):
            return None  # 跳过模式不走缓存

        t_venv = _TEMPLATE_VENV_DIR
        t_python = t_venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        t_marker = t_venv / ".installed"

        # 快速路径：模板 venv 存在且标记文件存在 → 视为就绪
        if t_python.exists() and t_marker.exists():
            return t_venv

        # 需要创建/重建模板
        log(f"创建 venv 模板: {t_venv}")
        t_venv.parent.mkdir(parents=True, exist_ok=True)
        if t_venv.exists():
            shutil.rmtree(t_venv)
        try:
            r = subprocess.run([sys.executable, "-m", "venv", str(t_venv)],
                               capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise RuntimeError(r.stderr)
        except Exception as e:
            log(f"模板 venv 创建失败（回退每任务独立创建）: {e}")
            return None

        # 安装 crawlo + aiomysql
        log("模板 venv 安装 crawlo（仅首次，后续任务直接复制）...")
        try:
            subprocess.run([str(t_python), "-m", "pip", "install", "--quiet",
                            "crawlo", "aiomysql", "-i", PIP_INDEX], timeout=600)
            t_marker.write_text(AGENT_VERSION)
            log("venv 模板就绪")
        except Exception as e:
            log(f"模板安装失败（回退每任务独立创建）: {e}")
            shutil.rmtree(t_venv, ignore_errors=True)
            return None

        return t_venv

    def _create_venv(self, base_dir: Path) -> str:
        """创建任务级虚拟环境：优先从模板复制（秒级），否则新建 + 安装。"""
        venv_dir = base_dir / ".venv"
        t_venv = self._ensure_template_venv()

        if t_venv is not None:
            # 模板命中：直接复制（~0.5s vs 30s+新建+pip install）
            try:
                shutil.copytree(str(t_venv), str(venv_dir), symlinks=True)
                python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                log(f"venv 从模板复制（秒级）: {python}")
                return str(python)
            except Exception as e:
                log(f"模板复制失败，回退新建: {e}")

        # 模板不可用：新建（原有逻辑）
        created = False
        try:
            r = subprocess.run(
                [sys.executable, "-m", "venv", str(venv_dir)],
                capture_output=True, text=True, timeout=180,
            )
            created = r.returncode == 0
        except Exception as e:
            log(f"python -m venv 失败: {e}")
        if not created:
            log("python -m venv 不可用，尝试 virtualenv")
            try:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--quiet", "virtualenv", "-i", PIP_INDEX],
                    timeout=300,
                )
                subprocess.run(
                    [sys.executable, "-m", "virtualenv", str(venv_dir)],
                    capture_output=True, text=True, timeout=180,
                )
            except Exception as e:
                raise RuntimeError(f"虚拟环境创建失败: {e}")

        python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.exists():
            raise RuntimeError(f"虚拟环境 python 不存在: {python}")
        log(f"虚拟环境已创建: {python}")
        return str(python)

    def _ensure_crawlo(self, python: str):
        """确保 venv 内可导入 crawlo（缺失则自动 pip 安装）"""
        # 测试/开发逃生阀：跳过 crawlo 安装（e2e 回归用纯标准库爬虫，无需框架）
        if os.environ.get("CRAWLO_AGENT_SKIP_CRAWLO_INSTALL", "").lower() in ("1", "true", "yes"):
            log("跳过 crawlo 安装（CRAWLO_AGENT_SKIP_CRAWLO_INSTALL 已设置）")
            return
        check = subprocess.run(
            [python, "-c", "import crawlo"],
            capture_output=True,
        )
        if check.returncode == 0:
            return

        log("检测到 crawlo 未安装，自动安装中...")
        try:
            r = subprocess.run(
                [python, "-m", "pip", "install", "--quiet", "crawlo", "aiomysql", "-i", PIP_INDEX],
                timeout=600, capture_output=True, text=True,
            )
        except Exception as e:
            raise RuntimeError(f"crawlo 安装失败: {e}")
        if r.returncode != 0:
            raise RuntimeError(f"crawlo 安装失败（返回码 {r.returncode}）: {(r.stderr or r.stdout or '').strip()[-500:]}")
        log("crawlo 安装完成")

    def _install_requirements(self, code_dir, python: str):
        """安装项目 requirements.txt（如存在，装进 venv）"""
        req_file = os.path.join(str(code_dir), "requirements.txt")
        if not os.path.exists(req_file):
            return
        log("检测到 requirements.txt，安装依赖...")
        try:
            r = subprocess.run(
                [python, "-m", "pip", "install", "-r", req_file, "-i", PIP_INDEX],
                timeout=600, capture_output=True, text=True,
            )
        except Exception as e:
            raise RuntimeError(f"项目依赖安装失败: {e}")
        if r.returncode != 0:
            raise RuntimeError(
                f"项目依赖安装失败（返回码 {r.returncode}）: {(r.stderr or r.stdout or '').strip()[-500:]}")
        log("项目依赖安装完成")

    # ============ 主循环 ============

    def run(self):
        log(f"CrawloPilot Agent v{AGENT_VERSION} 启动, server={self.server}, max_workers={self.max_workers}")
        while not self.register():
            time.sleep(5)

        threading.Thread(target=self._heartbeat_loop, daemon=True).start()

        while True:
            # 有空闲槽位时才领取新任务（避免长轮询阻塞导致已运行任务无法管理）
            with self._lock:
                running_count = len(self._running_tasks)
            if running_count >= self.max_workers:
                time.sleep(1)  # 满载，等一下再检查
                continue

            task = self.poll_task()
            if not task:
                time.sleep(max(1, int(self.poll_interval or 5)))
                continue
            task_id = task["task_id"]
            with self._lock:
                # 先占位，避免线程启动前下一轮又多领一个任务
                self._running_tasks.setdefault(task_id, {"proc": None, "workspace": None})
            t = threading.Thread(
                target=self.execute_task, args=(task,),
                daemon=True, name=f"task-{task_id}")
            t.start()
            log(f"任务 {task_id} 已提交（当前并发 {running_count + 1}/{self.max_workers}）")


# ====================================================================
# 以下逻辑与后端保持一致（Agent 是纯标准库脚本，不能 import 后端）：
#   build_run_command / find_project_root / plan_run  ↔ backend/app/services/crawlo_command.py
#   parse_metrics / judge_result                      ↔ backend/app/services/crawlo_metrics.py
# 修改任一侧时同步另一侧；backend/tests/test_crawlo_command.py 与 test_crawlo_metrics.py 会比对两边结果。
# ====================================================================

CRAWLO_CFG = "crawlo.cfg"


def uses_crawlo_cli(entry_file) -> bool:
    if not entry_file or not str(entry_file).strip():
        return True
    return os.path.basename(str(entry_file).strip().replace("\\", "/")) == "run.py"


def build_run_command(python, spider_name, entry_file=None, args=None):
    if not args:
        extra = []
    elif isinstance(args, str):
        extra = shlex.split(args)
    else:
        extra = [str(a) for a in args]
    if uses_crawlo_cli(entry_file):
        if not spider_name:
            raise ValueError("缺少爬虫名，无法生成 crawlo run 命令")
        return [python, "-m", "crawlo.cli", "run", spider_name, *extra]
    entry = str(entry_file).strip()
    if entry.endswith(".sh"):
        return ["bash", entry, *extra]
    return [python, entry, *extra]


def find_project_root(code_dir) -> Path:
    base = Path(code_dir)
    if (base / CRAWLO_CFG).is_file():
        return base
    try:
        candidates = sorted(
            child for child in base.iterdir()
            if child.is_dir() and not child.name.startswith(".")
            and (child / CRAWLO_CFG).is_file()
        )
    except OSError:
        return base
    if len(candidates) == 1:
        return candidates[0]
    return base


def plan_run(code_dir, python, spider_name, entry_file=None, args=None):
    cmd = build_run_command(python, spider_name, entry_file, args)
    cwd = find_project_root(code_dir) if uses_crawlo_cli(entry_file) else Path(code_dir)
    return cmd, cwd


_ITEMS_RE = re.compile(r"['\"](?:crawlo:)?item_successful_count['\"]\s*:\s*(\d+)")
_PAGES_RE = re.compile(r"['\"](?:crawlo:)?response_received_count['\"]\s*:\s*(\d+)")
_REASON_RE = re.compile(r"['\"]reason['\"]\s*:\s*['\"]([^'\"]*)['\"]")
_CRAWLED_RE = re.compile(
    r"(?:Crawled|crawled|已爬取)\s+(\d+)\s+(?:pages?|页).*?(\d+)\s+(?:items?|条)",
    re.IGNORECASE,
)
_ERROR_LINE_RE = re.compile(r"(?:\s-\sERROR:|\[ERROR\])")
ERROR_REASONS = frozenset({"error"})


def _last_match(pattern, text):
    last = None
    for m in pattern.finditer(text):
        last = m
    return last


def parse_metrics(log_text):
    """返回 {"pages", "items", "errors", "reason"}（统计字典取最后一处；errors 只数 ERROR 行）"""
    result = {"pages": 0, "items": 0, "errors": 0, "reason": None}
    if not log_text:
        return result
    mi = _last_match(_ITEMS_RE, log_text)
    mp = _last_match(_PAGES_RE, log_text)
    items = int(mi.group(1)) if mi else None
    pages = int(mp.group(1)) if mp else None
    if items is None or pages is None:
        mc = _last_match(_CRAWLED_RE, log_text)
        if mc:
            if pages is None:
                pages = int(mc.group(1))
            if items is None:
                items = int(mc.group(2))
    result["items"] = items or 0
    result["pages"] = pages or 0
    result["errors"] = sum(1 for line in log_text.splitlines() if _ERROR_LINE_RE.search(line))
    mr = _last_match(_REASON_RE, log_text)
    result["reason"] = mr.group(1) if mr else None
    return result


def judge_result(exit_code, metrics):
    """返回 (是否成功, 失败原因)：退出码非 0，或退出码 0 但 Crawlo 关闭原因属于错误类，均判失败"""
    if exit_code is None:
        return False, "进程退出码未知"
    if exit_code != 0:
        return False, f"进程退出码: {exit_code}"
    reason = metrics.get("reason")
    if reason and reason.strip().lower() in ERROR_REASONS:
        return False, f"Crawlo 关闭原因为 {reason}（退出码 0），按失败处理"
    return True, None


def _parse_timeout(*values):
    """取第一个可解析的超时值（秒）；0 或负数表示不限，返回 None"""
    for v in values:
        if v is None or v == "":
            continue
        try:
            n = int(float(v))
        except (TypeError, ValueError):
            continue
        return n if n > 0 else None
    return None


def _terminate(proc, grace=STOP_GRACE_SECONDS):
    """SIGTERM（整个进程组）→ 宽限 → SIGKILL"""
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _read_text(path) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def main():
    parser = argparse.ArgumentParser(description="CrawloPilot Agent")
    parser.add_argument("--server", default=DEFAULT_SERVER, help="管理服务器地址，如 http://127.0.0.1:18000")
    parser.add_argument("--token", required=True, help="节点注册令牌")
    parser.add_argument("--poll-interval", type=int, default=5, help="任务轮询间隔（秒）")
    parser.add_argument("--max-workers", type=int, default=int(os.environ.get("CRAWLO_AGENT_MAX_WORKERS", "2")),
                        help="最大并发任务数（默认 2，可由 CRAWLO_AGENT_MAX_WORKERS 环境变量覆盖）")
    args = parser.parse_args()

    client = AgentClient(args.server, args.token, args.poll_interval, args.max_workers)
    client.run()


if __name__ == "__main__":
    main()

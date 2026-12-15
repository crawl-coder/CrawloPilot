"""
本地爬虫执行器（非Docker模式）

支持通过 subprocess 在本地运行爬虫，不依赖 Docker。
管理进程生命周期：启动/停止/暂停(暂停进程)/恢复/状态查询/日志获取。

P0 止血：
- 运行命令统一由 crawlo_command 生成（python -m crawlo.cli run <spider>，cwd 为项目根）；
- 子进程环境改为白名单，不再继承控制面的全部环境变量（S1）；
- stdout 由读线程实时写入日志文件，读日志只读文件尾部，不再阻塞（R1）；
- 超时可配置（None / 0 不限），超时先 SIGTERM、宽限后 SIGKILL；
- 指标与成败判定统一走 crawlo_metrics（退出码 0 但 reason=error 判失败）。
"""

import os
import asyncio
import sys
import subprocess
import signal
import logging
from pathlib import Path
from datetime import datetime
from app.core.time_utils import cn_now
from typing import Dict, Optional, List
from dataclasses import dataclass, field
from threading import Lock, Thread

from app.core.database import SessionLocal
from app.core.config import settings
from app.models import TaskInstance, TaskStatus
from app.services import run_state
from app.services.crawlo_command import plan_run
from app.services.crawlo_metrics import parse_metrics, judge_result
from app.services.task_logs import LOGS_DIR, read_tail_lines

logger = logging.getLogger(__name__)

# 超时后 SIGTERM → SIGKILL 的宽限秒数
STOP_GRACE_SECONDS = 10

# 子进程可继承的控制面环境变量（白名单）。其余一律不传，避免泄露数据库口令、密钥等。
ENV_WHITELIST = (
    "PATH", "HOME", "LANG", "TZ", "TMPDIR", "PYTHONUNBUFFERED",
    "USER", "LOGNAME", "SHELL",
    "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP",  # Windows 运行所需
)
ENV_WHITELIST_PREFIXES = ("LC_",)


def get_run_python() -> str:
    """运行爬虫使用的解释器：LOCAL_EXECUTOR_PYTHON 优先，否则控制面自身的解释器"""
    return os.environ.get("LOCAL_EXECUTOR_PYTHON") or sys.executable


def build_child_env(task_id: str, spider_name: str, extra_env: Optional[Dict[str, str]] = None,
                    parent_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """构造子进程环境：白名单 + LOCAL_EXECUTOR_ENV_PASSTHROUGH 指定的变量 + 任务变量"""
    parent = os.environ if parent_env is None else parent_env
    passthrough = {
        name.strip() for name in parent.get("LOCAL_EXECUTOR_ENV_PASSTHROUGH", "").split(",")
        if name.strip()
    }
    env = {}
    for key, value in parent.items():
        if key in ENV_WHITELIST or key in passthrough or key.startswith(ENV_WHITELIST_PREFIXES):
            env[key] = value
    env.update({
        "TASK_ID": str(task_id),
        "SPIDER_NAME": spider_name or "",
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    for key, value in (extra_env or {}).items():
        if key and value is not None:
            env[str(key)] = str(value)
    return env


def _parse_memory_limit(value) -> Optional[int]:
    """'256m' / '1g' / 512（MB）→ 字节数；空值或非法返回 None"""
    if value is None or str(value).strip() == "":
        return None
    mem = str(value).strip().lower()
    mult = 1024 * 1024
    if mem.endswith("g"):
        mult = 1024 ** 3
        mem = mem[:-1]
    elif mem.endswith("m"):
        mem = mem[:-1]
    try:
        n = int(float(mem) * mult)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


@dataclass
class LocalTaskConfig:
    """本地任务执行配置"""

    task_id: str
    spider_id: str
    spider_name: str

    # 代码目录（必填）
    code_dir: str

    # 入口文件：空或 run.py → python -m crawlo.cli run <spider>；其他脚本 → python <entry_file>
    entry_file: Optional[str] = None

    # 爬虫名称 (用于 crawlo run spider_name)
    spider_name_to_run: Optional[str] = None

    # 超时（秒），None 或 0 表示不限
    timeout: Optional[int] = None

    # 资源限制：memory_limit 生效（RLIMIT_AS）；cpu_limit 本地模式不生效（仅 Docker 有意义）
    memory_limit: Optional[str] = None
    cpu_limit: Optional[float] = None

    # 环境变量
    extra_env: Dict[str, str] = field(default_factory=dict)

    # 命令行参数（追加到启动命令末尾，如 "-a param=value"）
    args: Optional[str] = None


class LocalSpiderProcess:
    """单个本地爬虫进程管理器"""

    def __init__(self, task_id: str):
        self.task_id = task_id
        self.process: Optional[subprocess.Popen] = None
        self.status = TaskStatus.PENDING
        self.started_at: Optional[datetime] = None
        self.finished_at: Optional[datetime] = None
        self._log_file_path: Optional[str] = None
        self._log_file = None
        self._reader_thread: Optional[Thread] = None
        self._lock = Lock()

        # 爬虫指标
        self.pages_crawled: int = 0
        self.items_scraped: int = 0
        self.errors_count: int = 0
        self.close_reason: Optional[str] = None

    def start(self, config: LocalTaskConfig):
        """启动爬虫进程，并启动 stdout → 日志文件的读线程"""
        with self._lock:
            code_dir = Path(config.code_dir)
            if not code_dir.exists():
                raise FileNotFoundError(f"代码目录不存在: {code_dir}")

            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            self._log_file_path = str(LOGS_DIR / f"task_{self.task_id}.log")
            self._log_file = open(self._log_file_path, 'w', encoding='utf-8')

            cmd, cwd = plan_run(
                code_dir, get_run_python(),
                config.spider_name_to_run or config.spider_name,
                config.entry_file, config.args,
            )
            logger.info(f"[{self.task_id}] 启动命令: {' '.join(cmd)} (cwd={cwd})")
            env = build_child_env(config.task_id, config.spider_name, config.extra_env)

            memory_limit = config.memory_limit or os.environ.get("LOCAL_EXECUTOR_MEMORY_LIMIT") or None
            mem_bytes = _parse_memory_limit(memory_limit)

            def _set_limits():
                # 尽力而为：个别平台（如 macOS 的 RLIMIT_AS）不支持时跳过，不阻塞启动
                if not mem_bytes:
                    return
                try:
                    import resource
                    resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
                except (ValueError, OSError):
                    pass

            try:
                self.process = subprocess.Popen(
                    cmd,
                    cwd=str(cwd),
                    env=env,
                    preexec_fn=_set_limits if (mem_bytes and hasattr(os, "fork")) else None,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    bufsize=1,  # 行缓冲
                    start_new_session=True,  # 独立进程组，暂停/停止可覆盖子进程
                )
            except Exception as e:
                self.status = TaskStatus.FAILED
                if self._log_file:
                    self._log_file.write(f"[ERROR] 进程启动失败: {e}\n")
                    self._log_file.close()
                logger.error(f"[{self.task_id}] 进程启动失败: {e}")
                raise

            self.status = TaskStatus.RUNNING
            self.started_at = cn_now()
            self._reader_thread = Thread(
                target=self._read_stdout_to_logfile, daemon=True,
                name=f"stdout-{self.task_id}",
            )
            self._reader_thread.start()
            logger.info(f"[{self.task_id}] 进程已启动, PID={self.process.pid}")

    def _signal_group(self, sig):
        pid = self.process.pid
        if sys.platform == 'win32':
            if sig == signal.SIGTERM:
                self.process.terminate()
            else:
                self.process.kill()
            return
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            pass

    def terminate(self, grace: int = STOP_GRACE_SECONDS) -> bool:
        """SIGTERM → 宽限 → SIGKILL（暂停中的进程先 SIGCONT 让它能处理 SIGTERM）"""
        if not self.process or self.process.pid is None:
            return False
        if self.process.poll() is not None:
            return True
        logger.info(f"[{self.task_id}] 发送 SIGTERM 到进程组 {self.process.pid}")
        self._signal_group(signal.SIGTERM)
        if sys.platform != 'win32':
            try:
                os.killpg(self.process.pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
        try:
            self.process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            logger.warning(f"[{self.task_id}] 进程未在 {grace}s 内退出, SIGKILL")
            self._signal_group(signal.SIGKILL if sys.platform != 'win32' else signal.SIGTERM)
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return False
        return True

    def stop(self, timeout: int = STOP_GRACE_SECONDS) -> bool:
        """用户停止：终止进程并标记 CANCELLED"""
        with self._lock:
            if not self.process:
                return False
            try:
                if not self.terminate(grace=timeout):
                    return False
                if self.status in (TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.PENDING):
                    self.status = TaskStatus.CANCELLED
                self.finished_at = self.finished_at or cn_now()
                logger.info(f"[{self.task_id}] 进程已停止")
                return True
            except Exception as e:
                logger.error(f"[{self.task_id}] 停止进程失败: {e}")
                return False

    def get_status(self) -> Dict:
        """获取进程状态"""
        with self._lock:
            exit_code = self.process.poll() if self.process else None
            return {
                'task_id': self.task_id,
                'status': self.status.value,
                'pid': self.process.pid if self.process else None,
                'exit_code': exit_code,
                'started_at': self.started_at.isoformat() if self.started_at else None,
                'finished_at': self.finished_at.isoformat() if self.finished_at else None,
            }

    def _read_stdout_to_logfile(self):
        """持续读取进程 stdout 并写入日志文件（读线程是 stdout 的唯一读者）"""
        try:
            if not self.process or not self.process.stdout:
                return
            for line in iter(self.process.stdout.readline, ''):
                if self._log_file and not self._log_file.closed:
                    self._log_file.write(line)
                    self._log_file.flush()
                try:
                    from app.services.log_broadcaster import get_log_broadcaster
                    get_log_broadcaster().broadcast(self.task_id, line)
                except Exception:
                    pass
        except (ValueError, OSError) as e:
            logger.debug(f"[{self.task_id}] stdout 读取结束: {e}")
        except Exception as e:
            logger.error(f"[{self.task_id}] stdout 读取异常: {e}")
        finally:
            self._close_log_file()

    def wait_reader(self, timeout: float = 10):
        """等待读线程把剩余输出写完（孙进程持有管道时最多等 timeout 秒）"""
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=timeout)

    def _close_log_file(self):
        try:
            if self._log_file and not self._log_file.closed:
                self._log_file.close()
        except Exception:
            pass

    def get_logs(self, tail: int = 100) -> str:
        """读已落盘日志的末尾 N 行（不触碰 stdout 管道，不阻塞）"""
        if self._log_file_path:
            return '\n'.join(read_tail_lines(self._log_file_path, tail))
        return ""

    def parse_metrics_from_logs(self):
        """从日志文件解析指标（只读，不影响读线程写入）"""
        if not self._log_file_path or not os.path.exists(self._log_file_path):
            return None
        try:
            with open(self._log_file_path, 'r', encoding='utf-8', errors='replace') as f:
                metrics = parse_metrics(f.read())
            self.pages_crawled, self.items_scraped, self.errors_count = metrics.as_tuple()
            self.close_reason = metrics.reason
            return metrics
        except Exception as e:
            logger.error(f"[{self.task_id}] 指标解析失败: {e}")
            return None

    def poll(self) -> Optional[int]:
        if self.process:
            return self.process.poll()
        return None

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    @property
    def exit_code(self) -> Optional[int]:
        if self.process:
            return self.process.poll()
        return None


class LocalExecutor:
    """
    本地爬虫执行器

    - 进程生命周期管理（启动/停止/暂停/恢复）
    - 日志持久化到文件
    - 爬虫指标统计与成败判定
    - 进程完成后自动更新数据库状态
    """

    # 进程完成后在 active_tasks 中保留的时间（秒）
    RETENTION_SECONDS = 300

    def __init__(self):
        self.active_tasks: Dict[str, LocalSpiderProcess] = {}
        self._initialized = False

    async def initialize(self):
        if not self._initialized:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            logger.info("LocalExecutor 初始化完成（本地进程模式）")
            self._initialized = True

    async def execute_task(self, config: LocalTaskConfig) -> str:
        """启动本地任务（返回 task_id），由监控线程等待结束并回写状态"""
        await self.initialize()
        logger.info(f"执行本地任务 {config.task_id}: {config.spider_name}")
        process = LocalSpiderProcess(config.task_id)

        try:
            # QUEUED → PREPARING（claimed_at）；准备阶段被取消的任务不再启动
            run_state.mark_claimed(config.task_id)
            await asyncio.to_thread(self._install_requirements, config.code_dir)
            if not run_state.is_active(config.task_id):
                logger.info(f"[{config.task_id}] 任务在准备阶段已结束（被取消？），不再启动进程")
                return config.task_id

            process.start(config)
            self.active_tasks[config.task_id] = process

            if not run_state.set_running(
                config.task_id,
                process_id=process.process.pid if process.process else None,
            ):
                # 启动的同时任务已被取消 / 判定终态：立即终止刚启动的进程
                logger.warning(f"[{config.task_id}] 任务已不在活跃状态，终止刚启动的进程")
                await asyncio.to_thread(process.terminate)
                return config.task_id

            Thread(
                target=self._monitor_process,
                args=(config.task_id, process, config.timeout),
                daemon=True,
                name=f"monitor-{config.task_id}"
            ).start()

            logger.info(f"本地任务已启动: {config.task_id}, PID={process.process.pid if process.process else 'N/A'}")
            return config.task_id

        except Exception as e:
            logger.error(f"本地任务启动失败: {e}")
            self._update_task_completion(
                config.task_id, TaskStatus.FAILED, cn_now(), error_message=str(e),
                failure_class="env_error",
            )
            raise

    def _install_requirements(self, code_dir: str):
        """安装爬虫项目依赖（requirements.txt），避免运行时缺库"""
        req_file = os.path.join(code_dir, "requirements.txt")
        if not os.path.exists(req_file):
            return
        logger.info(f"检测到 requirements.txt，安装依赖: {req_file}")
        try:
            subprocess.run(
                [get_run_python(), "-m", "pip", "install", "-r", req_file,
                 "-i", os.environ.get("PIP_INDEX_URL", "https://pypi.tuna.tsinghua.edu.cn/simple")],
                timeout=600,
                check=True,
            )
        except Exception as e:
            logger.error(f"项目依赖安装失败: {e}")
            raise RuntimeError(f"requirements.txt 依赖安装失败: {e}") from e

    def _monitor_process(self, task_id: str, process: LocalSpiderProcess, timeout: Optional[int]):
        """等待进程结束（或超时），解析指标、判定成败、回写数据库"""
        try:
            import time as _time
            deadline = _time.monotonic() + timeout if timeout and timeout > 0 else None
            timed_out = False
            exit_code = None
            interval = max(1, settings.RUN_HEARTBEAT_INTERVAL_SECONDS)
            # 等待进程结束，期间按间隔写心跳（reaper 据此判定 LOST）
            while True:
                remaining = None if deadline is None else deadline - _time.monotonic()
                if remaining is not None and remaining <= 0:
                    break
                try:
                    exit_code = process.process.wait(
                        timeout=interval if remaining is None else min(interval, remaining))
                    break
                except subprocess.TimeoutExpired:
                    run_state.heartbeat(task_id)
            if exit_code is None and process.process.poll() is None:
                timed_out = True
                logger.warning(f"[{task_id}] 进程超时 ({timeout}s)，终止")
                with process._lock:
                    process.terminate()
                    if process.status in (TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.PENDING):
                        process.status = TaskStatus.TIMEOUT
                exit_code = process.process.poll()
            elif exit_code is None:
                exit_code = process.process.poll()

            process.wait_reader()
            process.finished_at = process.finished_at or cn_now()
            metrics = process.parse_metrics_from_logs()

            error_msg = None
            if timed_out:
                error_msg = f"任务超时 ({timeout}s)"
            elif process.status in (TaskStatus.RUNNING, TaskStatus.PENDING):
                from app.services.crawlo_metrics import CrawlMetrics
                ok, reason = judge_result(exit_code, metrics or CrawlMetrics())
                if ok:
                    process.status = TaskStatus.SUCCESS
                else:
                    process.status = TaskStatus.FAILED
                    tail = process.get_logs(tail=30).strip()
                    error_msg = reason + (f"\n{tail[-800:]}" if tail else "")

            self._update_task_completion(
                task_id,
                process.status,
                process.finished_at,
                process.pages_crawled,
                process.items_scraped,
                process.errors_count,
                error_message=error_msg,
                exit_code=exit_code,
                finish_reason=process.close_reason,
            )
            logger.info(
                f"[{task_id}] 进程完成: exit_code={exit_code}, status={process.status.value}, "
                f"pages={process.pages_crawled}, items={process.items_scraped}, "
                f"errors={process.errors_count}, reason={process.close_reason}"
            )
        except Exception as e:
            logger.error(f"[{task_id}] 进程监控异常: {e}")
            process.status = TaskStatus.FAILED
            process.finished_at = cn_now()
            self._update_task_completion(
                task_id, TaskStatus.FAILED, process.finished_at, 0, 0, 0, error_message=str(e)
            )
        finally:
            Thread(target=self._delayed_cleanup, args=(task_id,), daemon=True,
                   name=f"cleanup-{task_id}").start()

    def has_task(self, task_id: str) -> bool:
        """是否持有任务的进程句柄（停止前判断；找不到时不改状态，返回 409）"""
        process = self.active_tasks.get(str(task_id))
        return bool(process and process.is_running)

    def _delayed_cleanup(self, task_id: str):
        import time
        time.sleep(self.RETENTION_SECONDS)
        self.active_tasks.pop(task_id, None)

    async def stop_task(self, task_id: str) -> bool:
        """停止本地任务；找不到进程句柄返回 False"""
        process = self.active_tasks.get(task_id)
        if not process:
            logger.warning(f"未找到任务进程: {task_id}")
            return False

        success = await asyncio.to_thread(process.stop)
        if success:
            await asyncio.to_thread(process.wait_reader, 5)
            process.parse_metrics_from_logs()
            self._update_task_completion(
                task_id,
                TaskStatus.CANCELLED,
                process.finished_at or cn_now(),
                process.pages_crawled,
                process.items_scraped,
                process.errors_count
            )
        return success

    async def pause_task(self, task_id: str) -> bool:
        """暂停本地任务（暂停进程组）"""
        process = self.active_tasks.get(task_id)
        if not process or not process.process:
            return False
        try:
            pid = process.process.pid
            if sys.platform == 'win32':
                os.kill(pid, signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(pid, signal.SIGSTOP)
            process.status = TaskStatus.PAUSED
            self._transition(task_id, {TaskStatus.RUNNING}, TaskStatus.PAUSED, desired_state="pause")
            logger.info(f"任务 {task_id} 已暂停")
            return True
        except Exception as e:
            logger.error(f"暂停任务失败: {e}")
            return False

    async def resume_task(self, task_id: str) -> bool:
        """恢复本地任务"""
        process = self.active_tasks.get(task_id)
        if not process or not process.process:
            return False
        try:
            pid = process.process.pid
            if sys.platform != 'win32':
                os.killpg(pid, signal.SIGCONT)
            process.status = TaskStatus.RUNNING
            self._transition(task_id, {TaskStatus.PAUSED}, TaskStatus.RUNNING, desired_state="run")
            logger.info(f"任务 {task_id} 已恢复")
            return True
        except Exception as e:
            logger.error(f"恢复任务失败: {e}")
            return False

    def get_task_status(self, task_id: str) -> Optional[Dict]:
        """获取本地任务状态（先查活动进程，再查数据库）"""
        process = self.active_tasks.get(task_id)
        if process:
            status = process.get_status()
            status['pages_crawled'] = process.pages_crawled
            status['items_scraped'] = process.items_scraped
            status['errors_count'] = process.errors_count
            return status

        db = SessionLocal()
        try:
            task = db.query(TaskInstance).filter(TaskInstance.id == task_id).first()
            if task:
                return {
                    'task_id': task_id,
                    'status': task.status.value if hasattr(task.status, 'value') else str(task.status),
                    'pid': task.process_id,
                    'exit_code': None,
                    'started_at': task.started_at.isoformat() if task.started_at else None,
                    'finished_at': task.finished_at.isoformat() if task.finished_at else None,
                    'pages_crawled': task.pages_crawled or 0,
                    'items_scraped': task.items_scraped or 0,
                    'errors_count': task.errors_count or 0,
                    'duration': float(task.duration) if task.duration else None,
                }
        except Exception as e:
            logger.error(f"查询数据库任务状态失败: {e}")
        finally:
            db.close()
        return None

    def get_task_logs(self, task_id: str, tail: int = 100) -> str:
        """读日志文件末尾 N 行（运行中与已结束一致，均不阻塞）"""
        lines = read_tail_lines(LOGS_DIR / f"task_{task_id}.log", tail)
        if lines:
            return '\n'.join(lines)
        return "无日志（进程可能尚未启动或日志已清理）"

    def _transition(self, task_id: str, from_set, to: TaskStatus, **fields) -> bool:
        """非终态转换（暂停 / 恢复），经 run_state"""
        db = SessionLocal()
        try:
            return run_state.transition(db, task_id, from_set, to, **fields)
        except Exception as e:
            logger.error(f"[{task_id}] 状态转换失败: {e}")
            db.rollback()
            return False
        finally:
            db.close()

    def _update_task_completion(
        self,
        task_id: str,
        status: TaskStatus,
        finished_at: datetime,
        pages_crawled: int = 0,
        items_scraped: int = 0,
        errors_count: int = 0,
        error_message: str = None,
        **kwargs,
    ):
        """写终态（经 run_state.complete_run：条件 UPDATE，终态不可覆盖；STOPPING 下记为 CANCELLED）"""
        return run_state.complete_run(
            task_id, status, finished_at,
            pages_crawled, items_scraped, errors_count, error_message, **kwargs,
        )

    async def cleanup(self):
        """清理所有活动任务"""
        logger.info("清理 LocalExecutor...")
        for task_id in list(self.active_tasks.keys()):
            await self.stop_task(task_id)
        self.active_tasks.clear()


# 全局实例
_local_executor: Optional[LocalExecutor] = None


def get_local_executor() -> LocalExecutor:
    """获取全局本地执行器实例"""
    global _local_executor
    if _local_executor is None:
        _local_executor = LocalExecutor()
    return _local_executor


__all__: List[str] = [
    "LocalTaskConfig", "LocalSpiderProcess", "LocalExecutor", "get_local_executor",
    "build_child_env", "get_run_python", "ENV_WHITELIST",
]

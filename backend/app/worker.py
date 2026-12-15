"""
后台任务与调度进程（V3 P2 起；3.0 现状）

进程角色（``settings.PROCESS_ROLE``）：

| 角色 | HTTP API | 调度引擎 + 周期任务 + 后台作业执行 |
|---|---|---|
| ``all``（默认） | 是 | 是 |
| ``api`` | 是 | 否（调度修改只写库；后台作业只写库排队） |
| ``scheduler`` | 否（``python -m app.worker`` / ``scripts/run_scheduler.py``） | 是 |

scheduler / all 角色运行的循环：
- 调度引擎：事实来源是数据库 ``schedule.next_fire_at``，每 ``SCHEDULER_TICK_INTERVAL_SECONDS`` 秒调用
  ``SchedulerService.tick()``（触发 + 错过补偿 + 补记中断触发 + 自动重试），无 APScheduler 内存 job、无选主锁；
  并发安全靠 ``SELECT ... FOR UPDATE SKIP LOCKED``（MySQL）+ 条件 UPDATE + 运行槽位唯一键；
- 运行回收（reaper）、代码包 / 工作目录 / event_outbox / 运行日志回收（含旧 ``_task_logs``，
  ``RUN_LOG_RETENTION_DAYS``）、项目 Git 自动同步、告警引擎（消费 event_outbox、扫描 schedule_fire /
  长时间未成功爬虫 / 离线服务器、发送 alert_outbox）、调度自动暂停检查、数据治理（任务记录保留）；
- 后台作业循环（services/job_queue.py）：领取 project_job / server_job 的 pending 作业执行，回收陈旧作业；
- 仅 ``LEGACY_EXECUTORS=true`` 时：旧节点健康检查、旧 Docker 执行器的任务镜像清理。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from pathlib import Path
from typing import List, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

PROCESS_ROLES = ("all", "api", "scheduler")


def process_role() -> str:
    role = (settings.PROCESS_ROLE or "all").strip().lower()
    if role not in PROCESS_ROLES:
        raise RuntimeError(f"PROCESS_ROLE 只能是 {' / '.join(PROCESS_ROLES)}，当前为 {settings.PROCESS_ROLE!r}")
    return role


def runs_background_tasks(role: Optional[str] = None) -> bool:
    """该角色的进程是否运行调度器与周期任务（api 角色不运行）"""
    role = role or process_role()
    return settings.BACKGROUND_TASKS_ENABLED and role in ("all", "scheduler")


# ==================== 周期任务 ====================

def _run_node_health_check():
    """节点健康检查（在后台线程执行，避免同步探测阻塞事件循环）"""
    from app.core.database import SessionLocal
    from app.services.node_service import NodeService
    from app.services.server_service import ServerService
    db = SessionLocal()
    try:
        NodeService(db).check_all_nodes_health_light()
        ServerService(db).aggregate_all_servers()
    finally:
        db.close()


async def _run_reaper_loop():
    """V3 P1 运行回收（app/services/run_reaper.py）：心跳超期 → LOST、排队 / 准备超时 → FAILED、
    STOPPING 宽限期收敛。首轮即启动对账（取代原 task_reconciler 只在启动时跑一次的逻辑）。"""
    from app.services.run_reaper import RunReaper
    reaper = RunReaper()
    while True:
        try:
            await asyncio.to_thread(reaper.tick)
        except Exception as e:
            logger.warning(f"运行回收（reaper）失败: {e}")
        await asyncio.sleep(max(5, settings.RUN_REAPER_INTERVAL_SECONDS))


async def _artifact_gc_loop():
    """代码包（code_revision）按引用计数 + 保留天数回收；顺带清理终态任务工作目录与过期 event_outbox"""
    while True:
        try:
            from app.services.run_reaper import gc_tick
            await asyncio.to_thread(gc_tick)
        except Exception as e:
            logger.warning(f"代码包回收失败: {e}")
        await asyncio.sleep(max(60, settings.ARTIFACT_GC_INTERVAL_SECONDS))


async def _project_sync_loop():
    """项目 Git 自动同步（V3 P3）：每 PROJECT_SYNC_INTERVAL_SECONDS 秒检查 auto_sync 项目是否需要同步。"""
    from app.services import git_mirror
    while True:
        try:
            result = await asyncio.to_thread(git_mirror.auto_sync_tick)
            if result.get("synced") or result.get("errors"):
                logger.info(f"项目自动同步: checked={result.get('checked')} synced={result.get('synced')} "
                            f"errors={result.get('errors')}")
        except Exception as e:
            logger.warning(f"项目自动同步失败: {e}")
        await asyncio.sleep(max(1, int(settings.PROJECT_SYNC_INTERVAL_SECONDS)))


async def _node_health_monitor_loop():
    """旧节点健康检查（仅 LEGACY_EXECUTORS=true 时启动）：每 60 秒轻量探活一次"""
    while True:
        try:
            await asyncio.to_thread(_run_node_health_check)
        except Exception as e:
            logger.warning(f"节点健康检查失败: {e}")
        await asyncio.sleep(60)


async def _job_queue_loop():
    """后台作业循环（services/job_queue.py）：启动即回收一次陈旧作业，之后每 JOB_POLL_INTERVAL_SECONDS 秒
    回收陈旧作业并领取 pending 的 project_job / server_job 在线程中执行。"""
    from app.services import job_queue
    while True:
        try:
            result = await asyncio.to_thread(job_queue.tick)
            for kind, stats in result.items():
                if stats.get("started") or stats.get("recovered"):
                    logger.info(f"后台作业（{kind}）: 领取 {stats.get('started')}，回收 {stats.get('recovered')}")
        except Exception as e:
            logger.warning(f"后台作业循环失败: {e}")
        await asyncio.sleep(max(1, int(settings.JOB_POLL_INTERVAL_SECONDS or 2)))


async def _alert_engine_loop():
    """V3 P4 告警引擎周期：消费事件 → 周期扫描 → 发送通知（不阻塞 API 请求）"""
    while True:
        try:
            from app.services.alert_engine import tick
            await asyncio.to_thread(tick)
        except Exception as e:
            logger.warning(f"告警引擎周期执行失败: {e}")
        await asyncio.sleep(max(1, int(settings.ALERT_ENGINE_INTERVAL_SECONDS)))


def _run_maintenance():
    """日常维护：任务记录保留清理；旧 Docker 执行器的任务镜像 GC 只在 LEGACY_EXECUTORS=true 时执行"""
    from app.services.maintenance_service import cleanup_task_records
    cleanup_task_records()
    if settings.LEGACY_EXECUTORS:
        from app.services.maintenance_service import cleanup_docker_images
        cleanup_docker_images()


async def _maintenance_loop():
    """数据治理：每天执行一次（任务记录保留；旧执行器开启时附带镜像 GC）"""
    while True:
        try:
            await asyncio.to_thread(_run_maintenance)
        except Exception as e:
            logger.warning(f"日常维护失败: {e}")
        await asyncio.sleep(86400)


def write_heartbeat_file(path: Optional[str], state: dict) -> None:
    """调度进程心跳文件（compose 健康检查读取）：原子替换写入 JSON。"""
    if not path:
        return
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except OSError as e:
        logger.warning(f"写调度心跳文件失败 {path}: {e}")


async def _schedule_engine_loop(scheduler_service):
    """V3 P4 调度引擎循环：每 SCHEDULER_TICK_INTERVAL_SECONDS 秒一轮。

    一轮 = schedule_engine.tick()（到期触发 / 重叠策略 / 错过补偿）+ retry_tick()（自动重试）。
    并发安全由 SELECT ... FOR UPDATE SKIP LOCKED（MySQL）+ 条件 UPDATE（CAS）+ 运行槽位唯一键保证。
    每轮写心跳文件（SCHEDULER_HEARTBEAT_FILE）。"""
    interval = max(1, int(settings.SCHEDULER_TICK_INTERVAL_SECONDS))
    while True:
        try:
            result = await asyncio.to_thread(scheduler_service.tick)
            fires = result.get("created") or []
            skipped = (result.get("skipped_overlap") or []) + (result.get("skipped_misfire") or [])
            if fires or skipped or result.get("failed"):
                logger.info(f"调度引擎: 触发 {len(fires)}，跳过 {len(skipped)}，失败 {len(result.get('failed') or [])}")
        except Exception as e:
            logger.warning(f"调度引擎 tick 失败: {e}")
        write_heartbeat_file(settings.scheduler_heartbeat_path, scheduler_service.state())
        await asyncio.sleep(interval)


async def _schedule_agent_check_loop():
    """V3 P5：旧执行器关闭时，启动即检查一次、之后每 SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS 秒检查一次，
    自动暂停目标没有 Agent v1 的启用调度（services/governance.py）。间隔为 0 时只在启动时检查。"""
    from app.services.governance import pause_schedules_without_agent
    while True:
        try:
            await asyncio.to_thread(pause_schedules_without_agent)
        except Exception as e:
            logger.warning(f"调度自动暂停检查失败: {e}")
        interval = int(settings.SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS or 0)
        if interval <= 0:
            return
        await asyncio.sleep(max(60, interval))


# ==================== 启停 ====================

class BackgroundTasks:
    """一组已启动的后台任务（lifespan 与调度进程共用）"""

    def __init__(self):
        self.tasks: List[asyncio.Task] = []
        self.scheduler_service = None

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        for t in self.tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self.tasks.clear()
        if self.scheduler_service is not None:
            try:
                await asyncio.to_thread(self.scheduler_service.shutdown)
            except Exception as e:
                logger.warning(f"停止调度器失败: {e}")


def init_process_services():
    """所有角色都需要的进程内服务：告警引擎就绪与 Redis 连接。"""
    # 告警引擎（V3 P4）：消费 event_outbox 与发送循环由 start_background_tasks 的周期任务启动
    try:
        from app.services.alert_engine import init_alert_engine
        init_alert_engine()
    except Exception as e:
        logger.warning(f"告警引擎启动失败（不影响正常运行）: {e}")
    # 初始化 Redis（Wave D：分布式模式基础设施，连接失败不阻断启动）
    try:
        from app.core.redis import init_redis
        init_redis()
    except Exception as e:
        logger.warning(f"Redis 初始化失败（不影响正常运行）: {e}")


def start_background_tasks() -> BackgroundTasks:
    """在当前事件循环里启动调度引擎、全部周期任务与后台作业循环（all / scheduler 角色）。
    调用前先 init_process_services()。"""
    bg = BackgroundTasks()
    # 运行回收（reaper）：首轮即启动对账（原 task_reconciler），之后周期执行
    bg.tasks.append(asyncio.create_task(_run_reaper_loop()))
    bg.tasks.append(asyncio.create_task(_artifact_gc_loop()))
    bg.tasks.append(asyncio.create_task(_project_sync_loop()))
    # 旧节点健康检查：只在旧执行器开启时运行（3.0 默认关闭）
    if settings.LEGACY_EXECUTORS:
        bg.tasks.append(asyncio.create_task(_node_health_monitor_loop()))
    bg.tasks.append(asyncio.create_task(_maintenance_loop()))
    # 后台作业（项目同步 / 构建、服务器 Agent 安装 / 升级 / 诊断）：领取执行 + 陈旧回收
    bg.tasks.append(asyncio.create_task(_job_queue_loop()))
    # 告警引擎（V3 P4）：消费事件、周期扫描、发送通知（仅 scheduler / all 角色）
    bg.tasks.append(asyncio.create_task(_alert_engine_loop()))

    # V3 P4 调度引擎（DB next_fire_at 驱动，无 APScheduler 内存 job）
    from app.services.scheduler_service import get_scheduler_service
    scheduler_service = get_scheduler_service()
    scheduler_service.start()
    bg.scheduler_service = scheduler_service
    bg.tasks.append(asyncio.create_task(_schedule_engine_loop(scheduler_service)))
    # V3 P5：旧执行器关闭时自动暂停目标没有 Agent v1 的调度
    bg.tasks.append(asyncio.create_task(_schedule_agent_check_loop()))
    logger.info("后台任务已启动：调度引擎、reaper、代码包 / 日志回收、数据治理、告警引擎、后台作业"
                + ("、旧节点健康检查" if settings.LEGACY_EXECUTORS else ""))
    return bg


# ==================== 调度进程入口 ====================

async def run_worker(stop_event: Optional[asyncio.Event] = None) -> None:
    """调度进程主循环：密钥校验 → 迁移版本检查 → 启动后台任务 → 等待信号退出。"""
    from app.core.health import warn_if_schema_outdated

    settings.validate_secrets()
    warn_if_schema_outdated()
    if not settings.BACKGROUND_TASKS_ENABLED:
        raise SystemExit("BACKGROUND_TASKS_ENABLED=false：调度进程没有可运行的任务")

    stop_event = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):  # Windows / 非主线程
            pass

    init_process_services()
    bg = start_background_tasks()
    logger.info("调度进程已启动（PROCESS_ROLE=scheduler）")
    try:
        await stop_event.wait()
    finally:
        await bg.stop()
        logger.info("调度进程已退出")


def check_heartbeat_file(path: Optional[str] = None, max_age: Optional[float] = None) -> tuple:
    """健康检查：心跳文件存在且足够新。返回 (ok, 说明)。"""
    path = path or settings.scheduler_heartbeat_path
    if not path:
        return False, "未配置 SCHEDULER_HEARTBEAT_FILE"
    if max_age is None:
        base = max(int(settings.SCHEDULER_SYNC_INTERVAL_SECONDS),
                   int(getattr(settings, "SCHEDULER_TICK_INTERVAL_SECONDS", 5) or 5))
        max_age = max(30, 3 * base)
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return False, f"读取心跳文件失败: {e}"
    age = time.time() - float(state.get("ts") or 0)
    if age > max_age:
        return False, f"心跳已 {int(age)} 秒未更新（上限 {int(max_age)} 秒）"
    return True, f"running={bool(state.get('running', state.get('leader')))}, age={int(age)}s"


def main(argv: Optional[list] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="CrawloPilot 调度进程（PROCESS_ROLE=scheduler）")
    parser.add_argument("--healthcheck", action="store_true",
                        help="只检查心跳文件是否新鲜（compose 健康检查用），0 = 健康")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    if args.healthcheck:
        ok, msg = check_heartbeat_file()
        print(msg)
        return 0 if ok else 1

    role = process_role()
    if role == "api":
        logger.error("PROCESS_ROLE=api 的配置不能启动调度进程（请设为 scheduler 或 all）")
        return 2
    asyncio.run(run_worker())
    return 0


if __name__ == "__main__":  # python -m app.worker
    raise SystemExit(main())

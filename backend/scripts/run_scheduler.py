"""
调度进程入口（V3 P2，PROCESS_ROLE=scheduler）

用法（在 backend/ 目录下）：
    PROCESS_ROLE=scheduler python scripts/run_scheduler.py         # 前台运行（SIGTERM / Ctrl-C 退出）
    python scripts/run_scheduler.py --healthcheck                  # 心跳文件是否新鲜（0 = 健康）

等价于 ``python -m app.worker``。运行：调度器（APScheduler + MySQL 选主锁 + 每 SCHEDULER_SYNC_INTERVAL_SECONDS
秒从 DB 增量同步调度定义）、运行回收（reaper）、代码包回收、节点健康检查、任务日志清理、数据治理。
api 进程设置 PROCESS_ROLE=api 后不再运行这些任务。只应运行一个副本（多副本时选主锁保证只有一个触发调度，
但周期任务会重复执行）。
"""
import os
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

# 未显式设置角色时，本入口按 scheduler 运行（.env 里的 PROCESS_ROLE=all 也允许：单机调试）
os.environ.setdefault("PROCESS_ROLE", "scheduler")

from app.worker import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

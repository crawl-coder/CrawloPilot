"""
任务终态写入（兼容入口）

V3 P1：终态写入并入 run_state（条件 UPDATE + event_outbox + 调度 / 爬虫统计 + 告警事件），
这里只保留旧函数名供存量调用方使用。新代码直接用 `run_state.complete_run`。
"""
from datetime import datetime
from typing import Optional

from app.models import TaskStatus
from app.services.run_state import TERMINAL_STATUSES, complete_run  # noqa: F401  TERMINAL_STATUSES 供旧调用方导入


def update_task_completion(
    task_id,
    status: TaskStatus,
    finished_at: datetime,
    pages_crawled: int = 0,
    items_scraped: int = 0,
    errors_count: int = 0,
    error_message: Optional[str] = None,
    deploy_mode: Optional[str] = None,
    container_id: Optional[str] = None,
    logs: Optional[str] = None,
    log_dir=None,
) -> bool:
    """原子写终态；任务已是终态时返回 False（不覆盖）。见 run_state.complete_run。"""
    return complete_run(
        task_id, status, finished_at,
        pages_crawled, items_scraped, errors_count, error_message,
        deploy_mode, container_id, logs, log_dir,
    )

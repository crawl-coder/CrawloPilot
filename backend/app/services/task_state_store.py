"""
TaskStateStore（兼容层）

V3 P1：状态写入的唯一入口改为 app/services/run_state.py（条件 UPDATE + event_outbox），
心跳改为写 task_instance.last_heartbeat_at、由 reaper（app/services/run_reaper.py）判定 LOST。
原来的 Redis 心跳分支已删除（R4：配置 Redis 后 heartbeat() 没有调用方，reaper 会把运行超过 3 分钟的
任务全部判为失败）。这里只保留方法名，转调 run_state，供存量调用方过渡。
"""
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models import TaskStatus
from app.services import run_state

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = run_state.TERMINAL_STATUSES


class TaskStateStore:
    """兼容层：全部转调 run_state"""

    def complete_task(self, task_id, status: TaskStatus, finished_at, pages_crawled: int = 0,
                      items_scraped: int = 0, errors_count: int = 0, error_message=None,
                      deploy_mode=None, container_id=None, logs=None, log_dir=None) -> bool:
        return run_state.complete_run(
            task_id, status, finished_at, pages_crawled, items_scraped, errors_count,
            error_message, deploy_mode, container_id, logs, log_dir,
        )

    def transition(self, db: Session, task_id, from_statuses: List[TaskStatus], to_status: TaskStatus,
                   payload: Optional[Dict[str, Any]] = None) -> bool:
        return run_state.transition(db, task_id, from_statuses, to_status, **(payload or {}))

    def heartbeat(self, task_id, metrics: Optional[Dict] = None):
        """执行器心跳：写 last_heartbeat_at（不再写 Redis）"""
        run_state.heartbeat(task_id)

    def update_stats(self, task_id, stats: Dict[str, Any]):
        """更新统计（新旧列双写）"""
        fields = {}
        for old, new in (("pages_crawled", "responses"), ("items_scraped", "items"), ("errors_count", "errors")):
            if old in stats:
                fields[old] = fields[new] = stats[old]
        if fields:
            run_state.heartbeat(task_id, **fields)


_store = TaskStateStore()


def get_task_state_store() -> TaskStateStore:
    return _store

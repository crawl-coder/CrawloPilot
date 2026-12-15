"""
存活 / 就绪检查（V3 P2）

- ``/livez``：进程存活（不访问任何依赖）；
- ``/readyz``：数据库可用、迁移版本等于代码期望的 head；本进程运行调度器（PROCESS_ROLE=all / scheduler）时
  另检查选主循环仍在运行（主实例或备实例都算就绪，只要求循环没有停摆）。
调度进程不提供 HTTP，compose 用 ``python -m app.worker --healthcheck``（心跳文件）判断。
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def expected_head() -> str:
    """代码期望的 alembic head（迁移链保证单一 head）"""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def current_revisions() -> List[str]:
    """库里的 alembic_version（没有该表返回空列表）"""
    from sqlalchemy import inspect, text
    from app.core.database import engine

    with engine.connect() as conn:
        if not inspect(conn).has_table("alembic_version"):
            return []
        return [r[0] for r in conn.execute(text("SELECT version_num FROM alembic_version"))]


def warn_if_schema_outdated() -> None:
    """库的 alembic_version 不是当前代码的 head 时告警（未运行 scripts/migrate.py）。"""
    try:
        head = expected_head()
        current = current_revisions()
        if current != [head]:
            logger.warning(
                f"数据库迁移版本 {current or '（无）'} 不是当前代码的 {head}，"
                f"请先运行 `python scripts/migrate.py`（docs/guides/migrations.md）"
            )
    except Exception as e:
        logger.warning(f"数据库迁移版本检查失败: {e}")


def readiness(role: Optional[str] = None) -> dict:
    """就绪检查结果：{"ready": bool, "role", "checks": {...}}。不返回异常文本（避免泄露部署细节）。"""
    from sqlalchemy import text
    from app.core.database import SessionLocal
    from app.worker import process_role, runs_background_tasks

    role = role or process_role()
    checks: dict = {}
    ready = True

    # 数据库
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
        checks["database"] = "ok"
    except Exception:
        logger.warning("就绪检查：数据库不可用", exc_info=True)
        checks["database"] = "error"
        ready = False

    # 迁移版本
    if checks["database"] == "ok":
        try:
            head = expected_head()
            current = current_revisions()
            checks["migration"] = {"expected": head, "current": current,
                                   "status": "ok" if current == [head] else "outdated"}
            if current != [head]:
                ready = False
        except Exception:
            logger.warning("就绪检查：读取迁移版本失败", exc_info=True)
            checks["migration"] = {"status": "error"}
            ready = False
    else:
        checks["migration"] = {"status": "unknown"}

    # 调度器（本进程运行调度器时）
    if runs_background_tasks(role):
        from app.services.scheduler_service import get_scheduler_service
        state = get_scheduler_service().state()
        alive = get_scheduler_service().loop_alive()
        checks["scheduler"] = {"running": state["running"], "leader": state["leader"], "last_tick": state.get("last_tick"),
                               "status": "ok" if alive else "stalled"}
        if not alive:
            ready = False

    return {"ready": ready, "role": role, "checks": checks}

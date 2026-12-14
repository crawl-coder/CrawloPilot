"""
数据库迁移与初始化（一次性执行，可重复运行）

用法（在 backend/ 目录下）：
    python scripts/migrate.py

docker-compose 的 migrate 服务与 start-dev.sh 都调用本脚本；任何一步失败都以非 0 退出，
不吞错误。

P0 的做法（V3 P1 会重建迁移基线，届时本脚本改为单纯的 `alembic upgrade head`）：
- alembic 目前有两个 head，空库执行 `alembic upgrade head` 会失败
  （docs/v3-refactor-plan.md 附录 A.3 R10）。因此：
  1. 空库（没有 alembic_version 记录）：按模型 `create_all` 建表，再 `alembic stamp heads`
     把两个 head 都标记为已执行；
  2. 已有库：`alembic upgrade heads` 补齐未执行的迁移，再 `create_all` 补建缺失的表
     （与 main.py 启动时的行为一致，只建缺失的表，不改已有表）。
- 最后幂等地运行 init_db.py（已存在的团队、角色、管理员会跳过）。
"""
import os
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(BACKEND_DIR)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

from app.core.database import Base, engine  # noqa: E402
import app.models  # noqa: E402,F401  注册全部模型


def _alembic_config() -> Config:
    return Config(os.path.join(BACKEND_DIR, "alembic.ini"))


def _has_alembic_version() -> bool:
    if "alembic_version" not in inspect(engine).get_table_names():
        return False
    with engine.connect() as conn:
        return conn.execute(text("SELECT COUNT(*) FROM alembic_version")).scalar() > 0


def main() -> int:
    cfg = _alembic_config()

    if _has_alembic_version():
        print("[migrate] 已有迁移记录：alembic upgrade heads")
        command.upgrade(cfg, "heads")
        print("[migrate] 补建缺失的表（create_all，不修改已有表）")
        Base.metadata.create_all(bind=engine)
    else:
        print("[migrate] 空库：create_all 建表")
        Base.metadata.create_all(bind=engine)
        print("[migrate] alembic stamp heads")
        command.stamp(cfg, "heads")

    print("[migrate] 初始化默认数据（init_db.py，幂等）")
    from init_db import init_database
    init_database()

    print("[migrate] 完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())

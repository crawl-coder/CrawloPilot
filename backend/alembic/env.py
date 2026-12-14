"""Alembic 运行环境。

数据库从哪里来（优先级从高到低）：
1. `config.attributes["connection"]`：调用方直接传入的 Connection（scripts/migrate.py、
   tests/test_migrations.py 用这种方式，保证迁移与比对用的是同一个连接）；
2. `alembic.ini` / `Config.set_main_option("sqlalchemy.url", ...)` 显式设置的 URL；
3. 应用配置 `settings.DATABASE_URL`（命令行 `alembic upgrade head` 的默认行为）。

迁移目录：`alembic/versions` 是 V3 新基线之后的迁移链（单一 head）。
旧迁移链归档在 `alembic/versions_legacy`，默认不被扫描；scripts/migrate.py 在切换存量库时
通过 `version_locations` 临时指向它。详见 docs/guides/migrations.md。
"""
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

import sys
import os

# Add the parent directory to sys.path to import app modules
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# 导入 app.core.database 时会注册 SQLite 方言下 BigInteger → INTEGER 的编译规则，
# 迁移里的 BigInteger 自增主键在 SQLite 上因此是 `INTEGER PRIMARY KEY`（可自增）。
from app.core.config import settings
from app.core.database import Base
from app.models import *  # noqa: F401,F403  注册全部模型

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# 被 migrate.py / 测试以编程方式调用时不重配日志（attributes 里带 configure_logger=False）
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# 未显式指定 URL 时使用应用配置
if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", settings.DATABASE_URL.replace("%", "%%"))

# add your model's MetaData object here
# for 'autogenerate' support
target_metadata = Base.metadata

_CONFIGURE_KW = dict(
    target_metadata=target_metadata,
    # SQLite 不支持部分 ALTER，统一走 batch_alter_table（copy-and-move）；
    # MySQL 上 batch 仍生成普通 ALTER 语句。
    render_as_batch=True,
    compare_type=True,
)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode（只生成 SQL，不连接数据库）。"""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **_CONFIGURE_KW,
    )

    with context.begin_transaction():
        context.run_migrations()


def _run_with_connection(connection) -> None:
    context.configure(connection=connection, **_CONFIGURE_KW)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_with_connection(connection)
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        _run_with_connection(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

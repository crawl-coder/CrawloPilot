import logging
import os
from sqlalchemy import BigInteger, create_engine, event
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError
from app.core.config import settings

logger = logging.getLogger(__name__)


@compiles(BigInteger, "sqlite")
def _bigint_as_integer_on_sqlite(type_, compiler, **kw):
    """SQLite 只有 `INTEGER PRIMARY KEY` 才会自增；模型主键都是 BigInteger，
    编译成 BIGINT 时插入的 id 为 NULL。SQLite 的 INTEGER 本身就是 64 位，
    这里只对 sqlite 方言生效（本地开发 start-dev.sh --local 与测试），MySQL 不受影响。"""
    return "INTEGER"


# SQLite 需要特殊配置 (check_same_thread=False)
if settings.DATABASE_TYPE == "sqlite":
    engine = create_engine(
        settings.DATABASE_URL,
        connect_args={"check_same_thread": False},
        pool_size=1,
    )
else:
    engine = create_engine(
        settings.DATABASE_URL,
        pool_size=10,
        max_overflow=20,
        pool_pre_ping=True,
        pool_recycle=3600,
        pool_timeout=30,
        connect_args={
            "connect_timeout": 10,
            "read_timeout": 30,
            "write_timeout": 30,
        },
        # SQL 日志默认关闭（DEBUG 模式下会很吵），需要时设 SQL_ECHO=true 打开
        echo=settings.DEBUG and os.environ.get("SQL_ECHO", "").lower() in ("1", "true", "yes"),
    )


@event.listens_for(engine, "connect")
def _set_session_timezone(dbapi_connection, connection_record):
    """数据库连接统一使用中国时区（UTC+8）"""
    try:
        cursor = dbapi_connection.cursor()
        cursor.execute("SET time_zone = '+08:00'")
        cursor.close()
    except Exception:
        # SQLite 等不支持 time_zone 的数据库忽略
        pass


@event.listens_for(engine, "connect")
def set_connect_timeout(dbapi_connection, connection_record):
    """设置连接超时"""
    try:
        cursor = dbapi_connection.cursor()
        cursor.execute("SET SESSION wait_timeout = 3600")
        cursor.execute("SET SESSION interactive_timeout = 3600")
        cursor.execute("SET SESSION net_read_timeout = 30")
        cursor.execute("SET SESSION net_write_timeout = 30")
        cursor.close()
    except Exception:
        pass


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """获取数据库会话（FastAPI依赖注入）"""
    db = SessionLocal()
    try:
        yield db
    except OperationalError as e:
        logger.error(f"Database operational error: {e}")
        db.rollback()
        raise
    finally:
        db.close()

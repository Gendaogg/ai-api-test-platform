from collections.abc import Generator
import logging

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

logger = logging.getLogger(__name__)

# 保留对 SQLite 的兼容判断：只有 SQLite 才需要 check_same_thread=False，连 MySQL 时传空字典
connect_args = (
    {"check_same_thread": False}
    if settings.database_url.startswith("sqlite")
    else {}
)

# 1. Engine（数据库引擎 + 连接池）
engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    pool_pre_ping=True,   # 每次借出连接前先 ping 一下，断开则自动重连
    pool_recycle=3600,    # 连接存活超过 1 小时自动回收重建，避开 MySQL wait_timeout
    echo=False,           # 调试时可临时改 True，在控制台打印实际执行的 SQL
)

# 2. SessionLocal（会话工厂）
SessionLocal = sessionmaker(
    autocommit=False,     # 关闭自动提交，由业务代码显式 db.commit() 控制事务
    autoflush=False,      # 关闭自动 flush，避免查询前意外把半成品数据刷进库
    bind=engine,
)


# 3. Base（ORM 表模型基类）
class Base(DeclarativeBase):
    pass


# 4. get_db（FastAPI 请求级依赖注入）
def get_db() -> Generator[Session, None, None]:
    """每个 HTTP 请求获取独立数据库会话，请求结束后必然关闭归还连接池。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema_updates(bind_engine: Engine = engine) -> None:
    """幂等补齐增量列（兼容既有 SQLite / MySQL 库在引入 Alembic 前平滑升级）。"""
    inspector = inspect(bind_engine)
    table_names = set(inspector.get_table_names())
    is_sqlite = bind_engine.dialect.name == "sqlite"

    def _add_column_if_missing(
        table: str,
        column: str,
        sqlite_ddl: str,
        generic_ddl: str,
        backfill_sql: str | None = None,
    ) -> None:
        if table not in table_names:
            return
        cols = {col["name"] for col in inspector.get_columns(table)}
        if column in cols:
            return
        ddl = sqlite_ddl if is_sqlite else generic_ddl
        with bind_engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))
            if backfill_sql:
                conn.execute(text(backfill_sql))
        logger.info("Added missing column %s.%s", table, column)

    _add_column_if_missing(
        "execution_tasks",
        "ai_summary",
        "ai_summary TEXT",
        "ai_summary TEXT",
    )
    _add_column_if_missing(
        "environments",
        "default_headers",
        "default_headers JSON NOT NULL DEFAULT '{}'",
        "default_headers JSON NULL",
        "UPDATE environments SET default_headers = '{}' WHERE default_headers IS NULL",
    )
    _add_column_if_missing(
        "environments",
        "timeout_seconds",
        "timeout_seconds FLOAT NOT NULL DEFAULT 10.0",
        "timeout_seconds FLOAT NOT NULL DEFAULT 10.0",
    )
    _add_column_if_missing(
        "environments",
        "verify_ssl",
        "verify_ssl BOOLEAN NOT NULL DEFAULT 1",
        "verify_ssl BOOLEAN NOT NULL DEFAULT 1",
    )
    _add_column_if_missing(
        "api_endpoints",
        "tags",
        "tags JSON NOT NULL DEFAULT '[]'",
        "tags JSON NULL",
        "UPDATE api_endpoints SET tags = '[]' WHERE tags IS NULL",
    )
    _add_column_if_missing(
        "test_cases",
        "enabled",
        "enabled BOOLEAN NOT NULL DEFAULT 1",
        "enabled BOOLEAN NOT NULL DEFAULT 1",
    )
    _add_column_if_missing(
        "test_cases",
        "body_type",
        "body_type VARCHAR(20) NOT NULL DEFAULT 'json'",
        "body_type VARCHAR(20) NOT NULL DEFAULT 'json'",
    )
    _add_column_if_missing(
        "test_cases",
        "path_params",
        "path_params JSON NOT NULL DEFAULT '{}'",
        "path_params JSON NULL",
        "UPDATE test_cases SET path_params = '{}' WHERE path_params IS NULL",
    )
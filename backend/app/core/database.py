from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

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
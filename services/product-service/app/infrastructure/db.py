"""product-service 数据库连接管理（单连接串：product_db，禁止跨库访问）。

由 shared.db.DBManager 提供：连接池 + session_scope + FastAPI get_db 依赖。
"""
from shared.config import get_settings
from shared.db import DBManager

settings = get_settings("product-service")

db = DBManager(
    settings.db_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_recycle=settings.db_pool_recycle,
)

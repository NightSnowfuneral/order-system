"""库存服务数据库连接管理（独立 inventory_db，禁止跨库连接）。"""
from shared.config import get_settings
from shared.db import DBManager

settings = get_settings("inventory-service")

db = DBManager(
    settings.db_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_recycle=3600,
)

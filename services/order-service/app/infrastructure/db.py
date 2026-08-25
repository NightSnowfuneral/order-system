"""订单服务数据库连接管理（独立 order_db，禁止跨库连接）。"""
from app.config import get_settings
from shared.db import DBManager

db = DBManager(
    get_settings().db_url,
    pool_size=get_settings().db_pool_size,
    max_overflow=get_settings().db_max_overflow,
    pool_recycle=3600,
)

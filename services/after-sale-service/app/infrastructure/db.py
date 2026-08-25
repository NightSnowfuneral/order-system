"""售后库连接（after_sale_db）：DBManager 单例（get_db 依赖见 app/api/deps.py）。"""
from app.config import get_settings
from shared.db import DBManager

db = DBManager(
    get_settings().db_url,
    pool_size=get_settings().db_pool_size,
    max_overflow=get_settings().db_max_overflow,
    pool_recycle=get_settings().db_pool_recycle,
)

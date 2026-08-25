"""API 依赖：数据库 Session（请求级创建/释放，事务边界 = 请求边界）。"""
from collections.abc import Generator

from sqlalchemy.orm import Session

from app.infrastructure.db import db


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：成功自动 commit，异常自动 rollback，最终关闭连接。"""
    yield from db.get_db()

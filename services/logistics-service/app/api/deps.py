"""API 依赖：数据库 Session / 下游客户端（与 payment-service 同模式）。"""
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.db import db
from app.infrastructure.service_client import ServiceClient


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：成功自动 commit，异常自动 rollback，最终关闭连接。"""
    yield from db.get_db()


@lru_cache(maxsize=1)
def get_service_client() -> ServiceClient:
    """下游客户端（order-service 内部端点；测试用依赖覆盖替换为假实现）。

    单例缓存：共享 keep-alive 连接池（见 ServiceClient 注释），避免每请求新建 TCP。
    """
    settings = get_settings()
    return ServiceClient(
        order_service_url=settings.order_service_url,
        jwt_secret=settings.jwt_secret,
        timeout=settings.downstream_timeout,
    )

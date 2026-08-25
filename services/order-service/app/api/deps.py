"""API 依赖：数据库 Session / 下游服务客户端 / 任一权限校验。"""
from collections.abc import Generator, Callable
from functools import lru_cache

from fastapi import Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.db import db
from app.infrastructure.service_client import ServiceClient
from shared import errors
from shared.auth import USER_TOKEN, decode_token, ensure_token_type
from shared.exceptions import ForbiddenError, UnauthorizedError


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：成功自动 commit，异常自动 rollback，最终关闭连接。"""
    yield from db.get_db()


@lru_cache(maxsize=1)
def get_service_client() -> ServiceClient:
    """下游服务客户端（product/inventory/logistics 内部端点；测试用依赖覆盖替换为假实现）。

    单例缓存：共享 keep-alive 连接池（见 ServiceClient 注释），避免每请求新建 TCP。
    """
    settings = get_settings()
    return ServiceClient(
        product_service_url=settings.product_service_url,
        inventory_service_url=settings.inventory_service_url,
        logistics_service_url=settings.logistics_service_url,
        jwt_secret=settings.jwt_secret,
        timeout=settings.downstream_timeout,
    )


def require_any_permission(secret: str, *permissions: str) -> Callable:
    """鉴权 + 任一权限校验（多角色共享端点）。

    例：GET /api/v1/orders 同时服务 BUYER（order:view_self）与 MERCHANT
    （order:view_merchant）—— 持有任一权限即可通过，数据范围由业务层按角色隔离。
    """

    def dependency(request: Request) -> dict:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise UnauthorizedError("缺少 Authorization: Bearer <token>", code=errors.UNAUTHORIZED)
        payload = decode_token(auth[len("Bearer "):].strip(), secret)
        ensure_token_type(payload, USER_TOKEN)
        granted = set(payload.get("permissions") or [])
        if not (granted & set(permissions)):
            raise ForbiddenError(f"缺少权限: {'/'.join(permissions)}", code=errors.FORBIDDEN)
        request.state.user = payload
        return payload

    return dependency

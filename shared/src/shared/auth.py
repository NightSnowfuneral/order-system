"""Token 认证组件（JWT + service_token）。

设计依据 docs/permission-model.md 第五节：
- token_type=user：登录接口签发，含 user_id/username/roles/permissions/merchant_id；仅访问对外业务 API
- token_type=service：配置化 service_token；仅访问 /internal/** 端点
- 权限校验：断言「请求所需权限 ⊆ payload.permissions」
- 签名 HS256，密钥由各服务配置（jwt_secret），gateway 为唯一签发点
"""
import time
from typing import Callable, Sequence

import jwt as pyjwt
from fastapi import Depends, Request

from shared import errors
from shared.config import BaseServiceSettings
from shared.exceptions import ForbiddenError, UnauthorizedError

JWT_ALGORITHM = "HS256"
USER_TOKEN = "user"
SERVICE_TOKEN = "service"


# ---------------- 签发 / 校验 ----------------

def create_token(
    payload: dict,
    secret: str,
    expires_in: int = 7200,
    algorithm: str = JWT_ALGORITHM,
) -> str:
    """签发 JWT。payload 必须包含 user_id 与 token_type（user/service）。"""
    if "user_id" not in payload or "token_type" not in payload:
        raise ValueError("JWT payload 必须包含 user_id 与 token_type")
    now = int(time.time())
    claims = dict(payload)
    claims.setdefault("iat", now)
    claims["exp"] = now + expires_in
    return pyjwt.encode(claims, secret, algorithm=algorithm)


def decode_token(token: str, secret: str, algorithm: str = JWT_ALGORITHM) -> dict:
    """解码并验签 JWT；失败/过期抛 UnauthorizedError（401xx 细分码）。"""
    try:
        payload = pyjwt.decode(token, secret, algorithms=[algorithm])
    except pyjwt.ExpiredSignatureError:
        raise UnauthorizedError(errors.TOKEN_EXPIRED, code=errors.TOKEN_EXPIRED) from None
    except pyjwt.InvalidTokenError:
        raise UnauthorizedError(errors.TOKEN_INVALID, code=errors.TOKEN_INVALID) from None
    return payload


def ensure_token_type(payload: dict, expected: str) -> None:
    """token 类型校验：user token 禁止访问 /internal/**；service token 禁止访问业务 API。"""
    if payload.get("token_type") != expected:
        raise ForbiddenError("token 类型与端点不匹配", code=errors.TOKEN_TYPE_MISMATCH)


# ---------------- FastAPI 依赖 ----------------

def _extract_bearer(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise UnauthorizedError("缺少 Authorization: Bearer <token>", code=errors.UNAUTHORIZED)
    return auth[len("Bearer "):].strip()


def require_auth(secret: str) -> Callable:
    """依赖：解析并校验 Bearer JWT，payload 挂到 request.state.user。"""

    def dependency(request: Request) -> dict:
        token = _extract_bearer(request)
        payload = decode_token(token, secret)
        request.state.user = payload
        return payload

    return dependency


def require_permissions_with(secret: str, *permissions: str) -> Callable:
    """依赖：鉴权 + 权限校验（payload.permissions 必须包含全部给定权限）。"""

    def dependency(request: Request) -> dict:
        token = _extract_bearer(request)
        payload = decode_token(token, secret)
        ensure_token_type(payload, USER_TOKEN)
        granted = set(payload.get("permissions", []))
        missing = [p for p in permissions if p not in granted]
        if missing:
            raise ForbiddenError(f"缺少权限: {', '.join(missing)}", code=errors.FORBIDDEN)
        request.state.user = payload
        return payload

    return dependency


def require_permission(
    secret: str,
    permission: str,
    *,
    roles: Sequence[str] | None = None,
) -> Callable:
    """统一权限依赖：鉴权 + 用户 token 类型 + 可选角色限制 + 单权限校验。

    用法（业务端点）：
        @router.post("/ship")
        def ship(_: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_SHIP))):

    越权矩阵（BUYER 发货 / MERCHANT 确认收货 / 普通用户调 SYSTEM 接口等）由
    角色-权限装配保证：权限不在 payload.permissions 中即 403（40300）。
    roles 参数用于跨角色端点（如「商家与系统都可读」）显式收窄。
    """

    def dependency(request: Request) -> dict:
        token = _extract_bearer(request)
        payload = decode_token(token, secret)
        ensure_token_type(payload, USER_TOKEN)
        if roles and not (set(roles) & set(payload.get("roles") or [])):
            raise ForbiddenError(f"需要角色: {'/'.join(roles)}", code=errors.FORBIDDEN)
        granted = set(payload.get("permissions") or [])
        if permission not in granted:
            raise ForbiddenError(f"缺少权限: {permission}", code=errors.FORBIDDEN)
        request.state.user = payload
        return payload

    return dependency


def require_service_token(settings: BaseServiceSettings) -> Callable:
    """依赖：校验 X-Service-Token 请求头（内部端点 /internal/** 使用）。"""

    def dependency(request: Request) -> str:
        token = request.headers.get("X-Service-Token", "")
        if not token or token != settings.service_token:
            raise ForbiddenError("service_token 无效", code=errors.SERVICE_TOKEN_INVALID)
        return token

    return dependency


def service_token_header(token: str) -> dict:
    """服务间调用便捷函数：构造内部调用头。"""
    return {"X-Service-Token": token}

"""API Gateway 反向代理（基础设施职责，非业务功能）。

阶段3 骨架声明网关职责（统一入口 / 统一错误 / /health），业务路由由本模块
按路径前缀转发到对应业务服务：透传方法 / 请求头 / 请求体，原样返回响应。
- 服务地址全部经环境变量注入（PRODUCT_SERVICE_URL 等），容器内以服务名互访；
- 内部端点 /api/v1/internal/* 不对公网暴露（返回 404）；
- 未匹配的服务路径返回 404；下游不可达返回 503（网关自身异常，与业务错误码分离）。
"""
import os

import httpx
from fastapi import APIRouter, Request, Response

router = APIRouter()

# 公开路径前缀 → 环境变量名（服务内部地址）
_ROUTES = [
    ("/api/v1/products", "PRODUCT_SERVICE_URL"),
    ("/api/v1/categories", "PRODUCT_SERVICE_URL"),
    ("/api/v1/inventory", "INVENTORY_SERVICE_URL"),
    ("/api/v1/orders", "ORDER_SERVICE_URL"),
    ("/api/v1/payments", "PAYMENT_SERVICE_URL"),
    ("/api/v1/logistics", "LOGISTICS_SERVICE_URL"),
    ("/api/v1/after-sales", "AFTER_SALE_SERVICE_URL"),
]

# 透传白名单请求头（认证 / 内容类型 / 链路追踪）
_PASS_HEADERS = {"authorization", "content-type", "x-request-id", "user-agent"}

_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    """共享 keep-alive 连接池（复用下游连接；网关自身不持有业务状态）。"""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=30.0)
    return _client


@router.api_route("/api/v1/{path:path}",
                  methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(request: Request, path: str) -> Response:
    """按路径前缀转发；内部端点不暴露。"""
    full = f"/api/v1/{path}"
    if full.startswith("/api/v1/internal"):
        return Response(status_code=404, content=b'{"code":40400,"message":"not found"}',
                        media_type="application/json")

    target: str | None = None
    for prefix, env_name in _ROUTES:
        if full.startswith(prefix):
            base = os.getenv(env_name)
            if base:
                target = base + full
                break
    if target is None:
        return Response(status_code=404, content=b'{"code":40400,"message":"not found"}',
                        media_type="application/json")

    body = await request.body()
    headers = {k: v for k, v in request.headers.items()
               if k.lower() in _PASS_HEADERS}
    try:
        resp = await _get_client().request(request.method, target,
                                           content=body, headers=headers)
    except httpx.HTTPError as exc:
        return Response(
            status_code=503,
            content=f'{{"code":50300,"message":"gateway upstream error: '
                    f'{exc.__class__.__name__}"}}'.encode(),
            media_type="application/json",
        )
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get("content-type", "application/json"))

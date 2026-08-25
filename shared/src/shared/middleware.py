"""统一 request_id 中间件。

- 从请求头 X-Request-ID 读取（链路透传），缺失则生成 uuid4（短格式）。
- 写入 request.state.request_id 供业务代码取用；响应头回写 X-Request-ID。
- 同步写入 contextvar，日志过滤器自动带上 request_id（见 logging_config.py）。
"""
import contextvars
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def get_request_id() -> str:
    """当前请求的 request_id（日志/业务代码使用）。"""
    return request_id_var.get()


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        token = request_id_var.set(request_id)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = request_id
        return response

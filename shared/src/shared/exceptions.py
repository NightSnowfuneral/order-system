"""统一异常体系。

- AppError：业务异常基类（携带 HTTP 状态码 http_status + 统一错误码 code）。
- 各类业务异常子类对应常见状态码；业务阶段可继续细分（新增子类时复用 shared.errors 常量）。
- API 层统一捕获后返回 {code: 错误码, message, data: null, request_id}（见 response.py）。
"""
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from shared import errors
from shared.logging_config import logger
from shared.response import error


class AppError(Exception):
    """业务异常基类。"""

    code: int = errors.INTERNAL_ERROR
    http_status: int = 500
    message: str = "服务内部错误"

    def __init__(self, message: str | None = None, code: int | None = None):
        if message:
            self.message = message
        if code is not None:
            self.code = code
        super().__init__(self.message)


class BadRequestError(AppError):
    code = errors.BAD_REQUEST
    http_status = 400
    message = "请求参数错误"


class UnauthorizedError(AppError):
    code = errors.UNAUTHORIZED
    http_status = 401
    message = "未认证或认证已过期"


class ForbiddenError(AppError):
    code = errors.FORBIDDEN
    http_status = 403
    message = "无权限执行该操作"


class NotFoundError(AppError):
    code = errors.NOT_FOUND
    http_status = 404
    message = "资源不存在"


class ConflictError(AppError):
    code = errors.CONFLICT
    http_status = 409
    message = "资源状态冲突"


class ServiceUnavailableError(AppError):
    code = errors.DEPENDENCY_UNAVAILABLE
    http_status = 503
    message = "服务暂不可用"


class InternalServerError(AppError):
    code = errors.INTERNAL_ERROR
    http_status = 500
    message = "服务内部错误"


def register_exception_handlers(app: FastAPI) -> None:
    """注册统一异常处理器（每个服务 main.py 调用）。"""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content=error(code=exc.code, message=exc.message, request=request),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        detail = "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors())
        return JSONResponse(
            status_code=400,
            content=error(code=errors.VALIDATION_ERROR, message=f"请求参数校验失败: {detail}", request=request),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # 路由未命中(404)等框架异常映射到统一错误码
        code = errors.NOT_FOUND if exc.status_code == 404 else exc.status_code
        return JSONResponse(
            status_code=exc.status_code,
            content=error(code=code, message=str(exc.detail), request=request),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.error("未处理异常: %s", exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content=error(code=errors.INTERNAL_ERROR, message="服务内部错误", request=request),
        )

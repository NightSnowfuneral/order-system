"""API Gateway 网关服务入口。

阶段3 骨架：统一 request_id / 统一异常处理 / 统一响应结构 / 基础日志 / /health 端点。
业务路由由后续阶段在 app/api/ 下追加。
"""
from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.proxy import router as proxy_router
from shared.config import get_settings
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging
from shared.middleware import RequestIDMiddleware

settings = get_settings("gateway")
setup_logging("gateway", settings.log_level)


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="API Gateway 网关服务",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(proxy_router)
    register_exception_handlers(app)
    return app


app = create_app()

"""商品服务 Product Service 服务入口。

统一 request_id / 统一异常处理 / 统一响应结构 / 基础日志 / /health 端点；
业务路由：app/api/products.py（SPU/SKU 管理）与 app/api/categories（分类查询）。
"""
from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.internal import router as internal_router
from app.api.products import router as products_router
from shared.config import get_settings
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging
from shared.middleware import RequestIDMiddleware

settings = get_settings("product-service")
setup_logging("product-service", settings.log_level)


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="商品服务 Product Service",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(internal_router)
    app.include_router(products_router)
    register_exception_handlers(app)
    return app


app = create_app()

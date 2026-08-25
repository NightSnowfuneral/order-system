"""物流服务 Logistics Service 服务入口。

需求 5.5（F06 发货 / F07 确认收货联动）：
- 内部端点（SYSTEM 专属）：POST /api/v1/internal/shipments 创建物流单（order-service 发货调用）、
  GET /api/v1/internal/shipments/{order_no} 物流只读（订单详情聚合）。
- 对外端点：GET /api/v1/logistics/shipments/{order_no}（BUYER 查自己的物流）、
  POST /api/v1/logistics/shipments/{order_no}/sync（SYSTEM 物流状态同步）。
"""
from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.internal import router as internal_router
from app.api.shipments import router as shipments_router
from shared.config import get_settings
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging
from shared.middleware import RequestIDMiddleware

settings = get_settings("logistics-service")
setup_logging("logistics-service", settings.log_level)


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="物流服务 Logistics Service",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(shipments_router)
    app.include_router(internal_router)
    register_exception_handlers(app)
    return app


app = create_app()

"""售后服务 After-sale Service 服务入口（需求 5.5 F09）。

统一 request_id / 统一异常处理 / 统一响应结构 / 基础日志 / /health 端点；
业务路由：app/api/after_sales.py（买家/商家售后操作）+ app/api/internal.py（退款重试）。
Outbox Relay 后台线程（同一 outbox 两事件类型，分队列投递）：
- RefundCompleted → order-service 消费（REFUNDING → CLOSED）
- after_sale.inventory_refund → inventory-service 消费（库存回补，幂等）
退款重试调度器后台线程：REFUNDING 超时未推进 → 自动重试（SYSTEM 身份）。
"""
import threading
import time

from fastapi import FastAPI

from app.api.after_sales import router as after_sales_router
from app.api.health import router as health_router
from app.api.internal import router as internal_router
from app.config import get_settings
from app.infrastructure.db import db
from app.infrastructure.service_client import ServiceClient
from app.scheduler import AfterSaleRefundScheduler
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging, logger
from shared.middleware import RequestIDMiddleware
from shared.outbox import OutboxRelay
from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQPublisher

settings = get_settings()
setup_logging("after-sale-service", settings.log_level)


def _relay_loop(publisher: RabbitMQPublisher, exchange: str, routing_key: str,
                routing_by_type: dict, interval: float) -> None:
    """后台 Outbox Relay：轮询 PENDING 事件发布到 RabbitMQ（断线自愈）。

    契约：默认 exchange（直连队列）+ 按事件类型分队列投递——
    RefundCompleted → order-service 消费；after_sale.inventory_refund → inventory-service 消费。
    """
    relay = OutboxRelay(db, publisher, exchange, routing_key=routing_key,
                        routing_by_type=routing_by_type)
    logger.info("Outbox Relay 启动（exchange=%r, routing_by_type=%s, interval=%ss）",
                exchange, routing_by_type, interval)
    while True:
        try:
            relay.pump()
        except Exception as exc:  # noqa: BLE001 —— relay 不能因单轮异常退出
            logger.warning("Outbox relay 单轮异常: %s", exc)
        time.sleep(interval)


def start_relay() -> None:
    """启动 Outbox Relay 后台线程（daemon：进程退出自动结束）。"""
    publisher = RabbitMQPublisher(settings.rabbitmq_url, app_name="after-sale-service")
    # 声明全部投递目标队列（mandatory=True 发布到未声明队列会被当作投递失败）
    publisher.declare_queue(settings.refunded_event_queue)        # order-service 消费
    publisher.declare_queue(settings.inventory_refund_queue)      # inventory-service 消费
    thread = threading.Thread(
        target=_relay_loop,
        args=(publisher, DEFAULT_EXCHANGE, settings.refunded_event_queue,
              {"RefundCompleted": settings.refunded_event_queue,
               "after_sale.inventory_refund": settings.inventory_refund_queue},
              settings.relay_interval_seconds),
        name="outbox-relay",
        daemon=True,
    )
    thread.start()


def start_scheduler() -> None:
    """启动退款重试调度器（F09：REFUNDING 超时自动重试，SYSTEM 身份后台执行）。"""
    client = ServiceClient(
        order_service_url=settings.order_service_url,
        payment_service_url=settings.payment_service_url,
        jwt_secret=settings.jwt_secret,
        timeout=settings.downstream_timeout,
    )
    AfterSaleRefundScheduler(client, settings.job_interval_seconds,
                             settings.refund_retry_delay_seconds).start()


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="售后服务 After-sale Service",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(after_sales_router)
    app.include_router(internal_router)
    register_exception_handlers(app)
    return app


app = create_app()

# 生产入口（uvicorn 加载模块级执行）；测试通过 ENABLE_RELAY=false /
# ENABLE_SCHEDULER=false 关闭
if settings.enable_relay:
    start_relay()
if settings.enable_scheduler:
    start_scheduler()

"""支付服务 Payment Service 服务入口（需求 5.4 模拟支付）。

统一 request_id / 统一异常处理 / 统一响应结构 / /health 端点；
业务路由：app/api/payments.py（发起/查询/回调）+ app/api/internal.py（F09 售后退款）。
Outbox Relay 后台线程：PENDING 事件 → RabbitMQ（order-service 消费 PaymentSucceeded）。
"""
import threading
import time

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.internal import router as internal_router
from app.api.payments import router as payments_router
from app.config import get_settings
from app.infrastructure.db import db
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging, logger
from shared.middleware import RequestIDMiddleware
from shared.outbox import OutboxRelay
from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQPublisher

settings = get_settings()
setup_logging("payment-service", settings.log_level)


def _relay_loop(publisher: RabbitMQPublisher, exchange: str, routing_key: str,
                interval: float) -> None:
    """后台 Outbox Relay：轮询 PENDING 事件发布到 RabbitMQ（断线自愈）。

    契约：默认 exchange（直连队列）+ routing_key=目标队列名，
    与 order-service 消费者声明（queue=payment.succeeded）一致。
    """
    relay = OutboxRelay(db, publisher, exchange, routing_key=routing_key)
    logger.info("Outbox Relay 启动（exchange=%r, routing_key=%s, interval=%ss）",
                exchange, routing_key, interval)
    while True:
        try:
            relay.pump()
        except Exception as exc:  # noqa: BLE001 —— relay 不能因单轮异常退出
            logger.warning("Outbox relay 单轮异常: %s", exc)
        time.sleep(interval)


def start_relay() -> None:
    """启动 Outbox Relay 后台线程（daemon：进程退出自动结束）。"""
    publisher = RabbitMQPublisher(settings.rabbitmq_url, app_name="payment-service")
    thread = threading.Thread(
        target=_relay_loop,
        args=(publisher, DEFAULT_EXCHANGE, settings.payment_event_queue,
              settings.relay_interval_seconds),
        name="outbox-relay",
        daemon=True,
    )
    thread.start()


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="支付服务 Payment Service",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(payments_router)
    app.include_router(internal_router)
    register_exception_handlers(app)
    return app


app = create_app()

# 生产入口（uvicorn 加载模块级执行）；测试通过 ENABLE_RELAY=false 关闭
if settings.enable_relay:
    start_relay()

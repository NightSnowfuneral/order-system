"""订单服务 Order Service 服务入口。

统一 request_id / 统一异常处理 / 统一响应结构 / 基础日志 / /health 端点；
业务路由：app/api/orders.py（买家/商家订单操作）+ app/api/internal.py（SYSTEM 内部操作）。
RabbitMQ 消费者后台线程：
- payment-consumer：消费 payment-service 的 PaymentSucceeded（支付成功 → PENDING_SHIPMENT，幂等）
- after-sale-consumer：消费 after-sale-service 的退款完成事件（REFUNDING → CLOSED，F09，幂等）
Outbox Relay 后台线程：PENDING 事件 → RabbitMQ（inventory-service 消费 OrderShipped，F06）。
"""
import threading
import time

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.internal import router as internal_router
from app.api.orders import router as orders_router
from app.application.job_worker import OrderJobWorker
from app.application.order_service import OrderService
from app.config import get_settings
from app.infrastructure.db import db
from app.infrastructure.service_client import ServiceClient
from app.scheduler import OrderJobScheduler
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging, logger
from shared.middleware import RequestIDMiddleware
from shared.outbox import OutboxRelay
from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQConsumer, RabbitMQPublisher, RedisIdempotencyStore
from shared.redis import RedisManager

settings = get_settings()
setup_logging("order-service", settings.log_level)


def _build_client() -> ServiceClient:
    """构造下游客户端（消费者/调度器共用）；单例复用 keep-alive 连接池。"""
    if not hasattr(_build_client, "_client"):
        _build_client._client = ServiceClient(
            product_service_url=settings.product_service_url,
            inventory_service_url=settings.inventory_service_url,
            logistics_service_url=settings.logistics_service_url,
            jwt_secret=settings.jwt_secret,
            timeout=settings.downstream_timeout,
        )
    return _build_client._client


def _on_payment_succeeded(message: dict) -> None:
    """消费 PaymentSucceeded：推进订单到 PENDING_SHIPMENT（状态机幂等）。"""
    payload = message.get("payload") or {}
    with db.session_scope() as session:
        OrderService(session, _build_client()).process_payment_succeeded(payload)


def _on_after_sale_refunded(message: dict) -> None:
    """消费 RefundCompleted（F09/C-8）：退款完成 → REFUNDING → CLOSED（状态机幂等）。"""
    payload = message.get("payload") or {}
    with db.session_scope() as session:
        OrderService(session, _build_client()).close_refunded(payload)


def start_consumer() -> None:
    """启动 PaymentSucceeded 消费者后台线程（daemon：进程退出自动结束）。"""
    store = RedisIdempotencyStore(RedisManager(settings.redis_url), prefix="order:consumed")
    consumer = RabbitMQConsumer(
        settings.rabbitmq_url,
        settings.payment_event_queue,
        _on_payment_succeeded,
        app_name="order-service",
        idempotency_store=store,
    )
    consumer.declare_queue()
    thread = threading.Thread(target=consumer.start, name="payment-consumer", daemon=True)
    thread.start()
    logger.info("PaymentSucceeded 消费者线程启动（queue=%s）", settings.payment_event_queue)


def start_after_sale_consumer() -> None:
    """启动售后退款完成消费者后台线程（F09：REFUNDING → CLOSED，幂等）。"""
    store = RedisIdempotencyStore(RedisManager(settings.redis_url), prefix="order:consumed")
    consumer = RabbitMQConsumer(
        settings.rabbitmq_url,
        settings.after_sale_refund_queue,
        _on_after_sale_refunded,
        app_name="order-service",
        idempotency_store=store,
    )
    consumer.declare_queue()
    thread = threading.Thread(target=consumer.start, name="after-sale-consumer", daemon=True)
    thread.start()
    logger.info("售后退款消费者线程启动（queue=%s）", settings.after_sale_refund_queue)


def _relay_loop(publisher: RabbitMQPublisher, exchange: str, routing_key: str,
                routing_by_type: dict, interval: float) -> None:
    """后台 Outbox Relay：轮询 PENDING 事件发布到 RabbitMQ（断线自愈）。

    契约：默认 exchange（直连队列）+ 按事件类型分队列投递——
    OrderShipped → order.shipped（inventory-service 消费）；
    OrderCreated → order.created（暂无消费者，仅留审计，避免污染发货队列）；
    OrderCancelled → order.cancelled（暂无消费者，仅留审计）。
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
    publisher = RabbitMQPublisher(settings.rabbitmq_url, app_name="order-service")
    # 声明全部投递目标队列（mandatory=True 发布到未声明队列会被当作投递失败）
    publisher.declare_queue(settings.ship_event_queue)   # OrderShipped → inventory 消费
    publisher.declare_queue("order.created")             # OrderCreated → 暂无消费者，留待后续订阅
    publisher.declare_queue("order.cancelled")           # OrderCancelled → 暂无消费者，留待后续订阅
    thread = threading.Thread(
        target=_relay_loop,
        args=(publisher, DEFAULT_EXCHANGE, settings.ship_event_queue,
              {"OrderShipped": settings.ship_event_queue,
               "OrderCreated": "order.created",
               "OrderCancelled": "order.cancelled"},
              settings.relay_interval_seconds),
        name="outbox-relay",
        daemon=True,
    )
    thread.start()


def start_scheduler() -> None:
    """启动订单任务调度器（F08：超时取消 + 自动确认，SYSTEM 身份后台执行）。"""
    client = ServiceClient(
        product_service_url=settings.product_service_url,
        inventory_service_url=settings.inventory_service_url,
        logistics_service_url=settings.logistics_service_url,
        jwt_secret=settings.jwt_secret,
        timeout=settings.downstream_timeout,
    )
    OrderJobScheduler(OrderJobWorker(client), settings.job_interval_seconds).start()


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="订单服务 Order Service",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(internal_router)
    app.include_router(orders_router)
    register_exception_handlers(app)
    return app


app = create_app()

# 生产入口（uvicorn 加载模块级执行）；测试通过 ENABLE_CONSUMER=false /
# ENABLE_RELAY=false / ENABLE_SCHEDULER=false 关闭
if settings.enable_consumer:
    start_consumer()
    start_after_sale_consumer()
if settings.enable_relay:
    start_relay()
if settings.enable_scheduler:
    start_scheduler()

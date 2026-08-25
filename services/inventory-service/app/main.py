"""库存服务 Inventory Service 服务入口。

统一 request_id / 统一异常处理 / 统一响应结构 / 基础日志 / /health 端点；
业务路由：app/api/internal.py（内部预占/释放/确认）+ app/api/inventory.py（商家查询/盘点/流水）。
RabbitMQ 消费者后台线程：
- order-shipped-consumer：消费 order-service 的 OrderShipped 事件（发货 → 确认扣减，F06）
- after-sale-refund-consumer：消费 after-sale-service 的退款完成事件
  （仅退释放锁定 / 退返已售回补，F09，幂等）
Outbox Relay 后台线程（C-8）：InventoryReleased 事件 → inventory.released 队列（暂无消费者）。
"""
import threading
import time

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.internal import router as internal_router
from app.api.inventory import router as inventory_router
from app.config import get_settings
from app.consumer import handle_after_sale_refund, handle_order_shipped
from app.infrastructure.db import db
from shared.exceptions import register_exception_handlers
from shared.logging_config import setup_logging, logger
from shared.middleware import RequestIDMiddleware
from shared.outbox import OutboxRelay
from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQConsumer, RabbitMQPublisher, RedisIdempotencyStore
from shared.redis import RedisManager

settings = get_settings()
setup_logging("inventory-service", settings.log_level)


def start_consumer() -> None:
    """启动 OrderShipped 消费者后台线程（daemon：进程退出自动结束）。"""
    store = RedisIdempotencyStore(RedisManager(settings.redis_url), prefix="inventory:consumed")
    consumer = RabbitMQConsumer(
        settings.rabbitmq_url,
        settings.order_event_queue,
        handle_order_shipped,
        app_name="inventory-service",
        idempotency_store=store,
    )
    consumer.declare_queue()
    thread = threading.Thread(target=consumer.start, name="order-shipped-consumer", daemon=True)
    thread.start()
    logger.info("OrderShipped 消费者线程启动（queue=%s）", settings.order_event_queue)


def start_after_sale_refund_consumer() -> None:
    """启动售后库存回补消费者后台线程（F09：仅退释放锁定 / 退返已售回补，幂等）。"""
    store = RedisIdempotencyStore(RedisManager(settings.redis_url), prefix="inventory:consumed")
    consumer = RabbitMQConsumer(
        settings.rabbitmq_url,
        settings.after_sale_refund_queue,
        handle_after_sale_refund,
        app_name="inventory-service",
        idempotency_store=store,
    )
    consumer.declare_queue()
    thread = threading.Thread(target=consumer.start,
                              name="after-sale-refund-consumer", daemon=True)
    thread.start()
    logger.info("售后库存回补消费者线程启动（queue=%s）", settings.after_sale_refund_queue)


def _relay_loop(publisher: RabbitMQPublisher, exchange: str, routing_key: str,
                routing_by_type: dict, interval: float) -> None:
    """后台 Outbox Relay：轮询 PENDING 事件发布到 RabbitMQ（断线自愈）。

    契约：默认 exchange（直连队列）+ 按事件类型分队列投递——
    InventoryReleased → inventory.released（暂无消费者，仅留审计）。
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
    publisher = RabbitMQPublisher(settings.rabbitmq_url, app_name="inventory-service")
    # 声明投递目标队列（mandatory=True 发布到未声明队列会被当作投递失败）
    publisher.declare_queue(settings.released_event_queue)   # InventoryReleased → 暂无消费者
    thread = threading.Thread(
        target=_relay_loop,
        args=(publisher, DEFAULT_EXCHANGE, settings.released_event_queue,
              {"InventoryReleased": settings.released_event_queue},
              settings.relay_interval_seconds),
        name="outbox-relay",
        daemon=True,
    )
    thread.start()


def create_app() -> FastAPI:
    """构造 FastAPI 应用（uvicorn 与测试共用）。"""
    app = FastAPI(
        title="库存服务 Inventory Service",
        version=settings.app_version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(internal_router)
    app.include_router(inventory_router)
    register_exception_handlers(app)
    return app


app = create_app()

# 生产入口（uvicorn 加载模块级执行）；测试通过 ENABLE_CONSUMER=false / ENABLE_RELAY=false 关闭
if settings.enable_consumer:
    start_consumer()
    start_after_sale_refund_consumer()
if settings.enable_relay:
    start_relay()

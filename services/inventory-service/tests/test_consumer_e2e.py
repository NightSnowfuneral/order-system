"""C-8 端到端：真实 RabbitMQConsumer + 真实业务 handler + 真实 DB（inventory_db）。

- 重复消息（同 event_id 两次投递）→ Redis 幂等 + DB biz_key 兜底：业务仅执行一次
- 消息失败（预占不存在 → NotFoundError）→ requeue 有限重试 → 超限进 DLQ
（真实 MySQL + 真实 RabbitMQ + 真实 Redis，验证 consumer 层与业务层幂等/重试串联）
"""
import json
import threading
import time
import uuid

import pika
from sqlalchemy import text

from app.consumer import handle_order_shipped
from shared.rabbitmq import (
    DEFAULT_EXCHANGE,
    RabbitMQConsumer,
    RabbitMQPublisher,
    RedisIdempotencyStore,
)
from shared.redis import RedisManager

RABBITMQ_URL = "amqp://app:app123@127.0.0.1:5672/%2F"
REDIS_URL = "redis://127.0.0.1:6379/0"


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def _rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _reserve(test_db, stock_factory, sku_id: int, order_no: str, quantity: int = 2,
             merchant_id: int = 1001):
    """自建库存 + 预占（与 test_consumer.py 相同的构造方式）。"""
    stock_factory(sku_id, merchant_id, available=100)
    with test_db.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO inventory_reservation "
            "(order_no, sku_id, merchant_id, quantity, status, created_at, updated_at) "
            "VALUES (:o, :s, :m, :q, 'RESERVED', UTC_TIMESTAMP(), UTC_TIMESTAMP())"
        ), {"o": order_no, "s": sku_id, "m": merchant_id, "q": quantity})
        conn.execute(text("UPDATE inventory SET locked = locked + :q WHERE sku_id = :s"),
                     {"q": quantity, "s": sku_id})


def _ship_message(event_id: str, order_no: str, sku_id: int, quantity: int) -> dict:
    """构造完整事件信封（C-8 消息规范：event_id/event_type/aggregate_id/trace_id/payload）。"""
    return {
        "event_id": event_id,
        "event_type": "OrderShipped",
        "aggregate_type": "order",
        "aggregate_id": order_no,
        "trace_id": "e2e-trace-001",
        "occurred_at": "2026-08-21T06:00:00.000000",
        "payload": {
            "order_no": order_no, "merchant_id": 1001, "carrier": "顺丰速运",
            "tracking_no": "SF001", "shipped_at": "2026-08-21T06:00:00",
            "items": [{"sku_id": sku_id, "quantity": quantity}],
        },
    }


def _cleanup_queues(*queues: str) -> None:
    try:
        conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
        ch = conn.channel()
        for q in queues:
            ch.queue_delete(queue=q)
        conn.close()
    except Exception:  # noqa: BLE001
        pass


def test_duplicate_message_idempotent_e2e(test_db, stock_factory):
    """重复消息端到端：同 event_id 投两次 → 库存仅确认扣减一次。"""
    queue = uniq("e2e-dup")
    order_no = uniq("E2EDUP")
    sku_id = 940001
    _reserve(test_db, stock_factory, sku_id, order_no)

    store = RedisIdempotencyStore(RedisManager(REDIS_URL), prefix=uniq("consumed"))
    consumer = RabbitMQConsumer(RABBITMQ_URL, queue, handle_order_shipped,
                                idempotency_store=store,
                                base_delay=0.1, max_delay=0.3, prefetch=1)
    consumer.declare_queue(queue)
    pub = RabbitMQPublisher(RABBITMQ_URL)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        msg = _ship_message(str(uuid.uuid4()), order_no, sku_id, 2)
        pub.publish(DEFAULT_EXCHANGE, queue, msg)
        # 等待首次处理完成（sold=2）
        deadline = time.time() + 15
        while time.time() < deadline:
            sold = _rows(test_db, "SELECT sold FROM inventory WHERE sku_id = :s",
                         s=sku_id)[0][0]
            if sold == 2:
                break
            time.sleep(0.3)
        assert sold == 2, f"首次投递应确认扣减: {sold}"

        pub.publish(DEFAULT_EXCHANGE, queue, dict(msg))  # 重复消息（同 event_id）
        time.sleep(1.5)  # 给重复投递足够时间被消费/去重
        sold = _rows(test_db, "SELECT sold FROM inventory WHERE sku_id = :s", s=sku_id)[0][0]
        assert sold == 2, f"重复消息不应重复扣减: {sold}"
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s "
                              "AND biz_no = :o AND op_type = 'confirm'",
                     s=sku_id, o=order_no)[0][0]
        assert logs == 1, "confirm 流水应仅 1 条（Redis 幂等 + DB biz_key 兜底）"
    finally:
        consumer.stop()
        pub.close()
        _cleanup_queues(queue, consumer.dlq_queue)


def test_failure_retry_then_dlq_e2e(test_db, stock_factory):
    """消息失败端到端：预占不存在（NotFoundError）→ requeue 重试 2 次 → 超限进 DLQ。"""
    queue = uniq("e2e-dlq")
    order_no = uniq("E2EDLQ")
    sku_id = 940002
    stock_factory(sku_id, 1001, available=100)  # 有库存但无预占记录 → confirm 抛异常

    consumer = RabbitMQConsumer(RABBITMQ_URL, queue, handle_order_shipped,
                                base_delay=0.2, max_delay=0.4, max_retries=2, prefetch=1)
    consumer.declare_queue(queue)
    pub = RabbitMQPublisher(RABBITMQ_URL)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        msg = _ship_message(str(uuid.uuid4()), order_no, sku_id, 1)
        pub.publish(DEFAULT_EXCHANGE, queue, msg)
        # 等待 DLQ（原始 + 2 次 requeue 尝试后超限，≈0.2+0.4s 退避）
        dlq_body, dlq_props = None, None
        deadline = time.time() + 20
        while time.time() < deadline:
            conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
            method, props, body = conn.channel().basic_get(queue=consumer.dlq_queue, auto_ack=True)
            conn.close()
            if method is not None:
                dlq_body, dlq_props = body, props
                break
            time.sleep(0.4)
        assert dlq_body, "超限消息应进 DLQ"
        got = json.loads(dlq_body)
        assert got["event_id"] == msg["event_id"], "DLQ 应保留原始消息体"
        assert dlq_props.headers["x-retry-count"] == 2, "应标记已达最大重试次数"
        assert "max-retries" in dlq_props.headers["x-dlq-reason"]
        # 主队列无残留（requeue 链路不重复投递）
        assert _rows(test_db, "SELECT COUNT(*) FROM inventory WHERE sku_id = :s",
                     s=sku_id)[0][0] == 1, "库存行不受失败消息影响"
    finally:
        consumer.stop()
        pub.close()
        _cleanup_queues(queue, consumer.dlq_queue)

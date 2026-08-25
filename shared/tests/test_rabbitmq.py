"""RabbitMQ 组件集成测试（真实 RabbitMQ：confirm / ack / 幂等 / 重试 / DLQ / trace_id）。"""
import json
import threading
import time
import uuid

import pika
import pytest

from shared.rabbitmq import (
    DEFAULT_EXCHANGE,
    RabbitMQConsumer,
    RabbitMQPublisher,
    RedisIdempotencyStore,
    RETRY_COUNT_HEADER,
)
from shared.redis import RedisManager

RABBITMQ_URL = "amqp://app:app123@127.0.0.1:5672/%2F"


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def _cleanup(conn: pika.BlockingConnection, *queues: str) -> None:
    try:
        ch = conn.channel()
        for q in queues:
            ch.queue_delete(queue=q)
        conn.close()
    except Exception:  # noqa: BLE001
        pass


class _Handler:
    """可编程 handler：记录收到的消息，可配置失败次数。"""

    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.received: list[dict] = []
        self.lock = threading.Lock()
        self.event = threading.Event()

    def __call__(self, message: dict) -> None:
        with self.lock:
            self.received.append(message)
            if self.fail_times > 0:
                self.fail_times -= 1
                raise RuntimeError(f"模拟失败，剩余 {self.fail_times}")
        self.event.set()


def _drain_queue(url: str, queue: str) -> list[dict]:
    """一次性把队列里现存消息全取出（验证 DLQ 内容）。"""
    conn = pika.BlockingConnection(pika.URLParameters(url))
    ch = conn.channel()
    messages = []
    while True:
        method, _, body = ch.basic_get(queue=queue, auto_ack=True)
        if method is None:
            break
        messages.append(body)
    conn.close()
    return messages


def test_publish_requires_event_id_and_trace_id(publisher: RabbitMQPublisher):
    with pytest.raises(ValueError):
        publisher.publish(DEFAULT_EXCHANGE, "x", {"event_type": "test.event"})  # 缺 event_id/trace_id
    with pytest.raises(ValueError):
        publisher.publish(DEFAULT_EXCHANGE, "x", {"event_id": "e1", "event_type": "test.event"})  # 缺 trace_id


def test_publisher_confirm_roundtrip(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """publisher confirm 发布 → 独立消费验证消息完整（event_id/trace_id 必带）。"""
    queue = uniq("roundtrip")
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    ch.queue_declare(queue=queue)
    ch.queue_purge(queue=queue)
    try:
        message = {
            "event_id": str(uuid.uuid4()),
            "event_type": "test.roundtrip",
            "aggregate_type": "order",
            "aggregate_id": "SO001",
            "trace_id": "trace-abc",
            "payload": {"k": "v"},
        }
        assert publisher.publish(DEFAULT_EXCHANGE, queue, message) is True  # broker 已 confirm

        method, _, body = ch.basic_get(queue=queue, auto_ack=True)
        assert method is not None, "消息未被路由"
        import json
        got = json.loads(body)
        assert got["event_id"] == message["event_id"]
        assert got["trace_id"] == "trace-abc"
        assert got["payload"] == {"k": "v"}
    finally:
        _cleanup(conn, queue)


def test_consumer_ack_success(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    queue = uniq("ack")
    handler = _Handler()
    store = RedisIdempotencyStore(redis_manager, prefix=uniq("consumed"))
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler, idempotency_store=store,
        base_delay=0.1, max_delay=0.3, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        message = {
            "event_id": str(uuid.uuid4()), "event_type": "test.ack",
            "aggregate_type": "order", "aggregate_id": "SO1",
            "trace_id": "trace-1", "payload": {},
        }
        publisher.publish(DEFAULT_EXCHANGE, queue, message)
        assert handler.event.wait(timeout=10), "handler 未收到消息"
        time.sleep(0.3)
        assert len(handler.received) == 1
        assert _drain_queue(RABBITMQ_URL, queue) == [], "成功 ack 后队列不应残留消息"
        assert store.is_processed(message["event_id"]), "成功处理后应标记幂等"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_consumer_idempotent_dedupe(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """同一 event_id 投递两次，handler 只执行一次（消费幂等）。"""
    queue = uniq("idem")
    handler = _Handler()
    store = RedisIdempotencyStore(redis_manager, prefix=uniq("consumed"))
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler, idempotency_store=store,
        base_delay=0.1, max_delay=0.3, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        message = {
            "event_id": str(uuid.uuid4()), "event_type": "test.dedupe",
            "aggregate_type": "order", "aggregate_id": "SO1",
            "trace_id": "trace-2", "payload": {},
        }
        publisher.publish(DEFAULT_EXCHANGE, queue, message)
        assert handler.event.wait(timeout=10)
        time.sleep(0.5)  # 等首次处理完成并标记
        publisher.publish(DEFAULT_EXCHANGE, queue, dict(message))  # 重复投递
        time.sleep(1.5)
        assert len(handler.received) == 1, f"重复消息不应再次处理: {len(handler.received)}"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_consumer_retry_then_success(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """失败重试：handler 前 2 次失败，第 3 次成功（有限重试 + 最终成功）。"""
    queue = uniq("retry-ok")
    handler = _Handler(fail_times=2)
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler,
        base_delay=0.2, max_delay=0.5, max_retries=5, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        message = {
            "event_id": str(uuid.uuid4()), "event_type": "test.retry",
            "aggregate_type": "order", "aggregate_id": "SO1",
            "trace_id": "trace-3", "payload": {},
        }
        publisher.publish(DEFAULT_EXCHANGE, queue, message)
        # 3 次处理（2 次失败 + 1 次成功）耗时 ≈ 0.2 + 0.4
        deadline = time.time() + 15
        while len(handler.received) < 3 and time.time() < deadline:
            time.sleep(0.2)
        assert len(handler.received) == 3, f"应重试 3 次: {len(handler.received)}"
        time.sleep(0.5)
        assert _drain_queue(RABBITMQ_URL, queue) == [], "成功后队列不应残留"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_consumer_max_retries_to_dlq(publisher: RabbitMQPublisher):
    """不允许无限重试：超过 max_retries 进 DLQ（保留原始消息 + 原因头）。"""
    queue = uniq("retry-dlq")
    handler = _Handler(fail_times=999)
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler,
        base_delay=0.1, max_delay=0.2, max_retries=2, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        message = {
            "event_id": str(uuid.uuid4()), "event_type": "test.dlq",
            "aggregate_type": "order", "aggregate_id": "SO1",
            "trace_id": "trace-4", "payload": {"n": 1},
        }
        publisher.publish(DEFAULT_EXCHANGE, queue, message)
        # 3 次尝试（1 次原始 + 2 次重投）≈ 0.1 + 0.2
        import json
        dlq_msg, dlq_props = None, None
        deadline = time.time() + 15
        while time.time() < deadline:
            conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
            ch = conn.channel()
            method, props, body = ch.basic_get(queue=consumer.dlq_queue, auto_ack=True)
            conn.close()
            if method is not None:
                dlq_msg, dlq_props = body, props
                break
            time.sleep(0.5)
        assert dlq_msg, "超限消息应进入 DLQ"
        got = json.loads(dlq_msg)
        assert got["event_id"] == message["event_id"], "DLQ 应保留原始消息体"
        # 验证 DLQ 属性带重试元数据
        assert dlq_props is not None
        assert dlq_props.headers.get(RETRY_COUNT_HEADER) == 2
        assert dlq_props.headers.get("x-dlq-reason"), "DLQ 应带失败原因"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_trace_id_propagated_to_handler(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """消息必带 trace_id：消费者侧透传一致。"""
    queue = uniq("trace")
    handler = _Handler()
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler,
        base_delay=0.1, max_delay=0.3, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        message = {
            "event_id": str(uuid.uuid4()), "event_type": "test.trace",
            "aggregate_type": "order", "aggregate_id": "SO1",
            "trace_id": "trace-chain-001", "payload": {},
        }
        publisher.publish(DEFAULT_EXCHANGE, queue, message)
        assert handler.event.wait(timeout=10)
        assert handler.received[0]["trace_id"] == "trace-chain-001"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_trace_id_inherited_to_contextvar(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """C-8 trace 续链：消费处理期间 request_id_var（contextvar）继承事件 trace_id。"""
    from shared.middleware import get_request_id

    queue = uniq("trace-ctx")
    seen: dict = {}

    def handler(message: dict) -> None:
        seen["request_id"] = get_request_id()

    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler,
        base_delay=0.1, max_delay=0.3, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        message = {
            "event_id": str(uuid.uuid4()), "event_type": "test.trace-ctx",
            "aggregate_type": "order", "aggregate_id": "SO1",
            "trace_id": "trace-ctx-999", "payload": {},
        }
        publisher.publish(DEFAULT_EXCHANGE, queue, message)
        deadline = time.time() + 10
        while "request_id" not in seen and time.time() < deadline:
            time.sleep(0.2)
        assert seen.get("request_id") == "trace-ctx-999", \
            "消费线程的 contextvar 应继承事件 trace_id（全链路可追踪）"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_consumer_invalid_json_to_dlq(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """消息体非法 JSON → 直接进 DLQ（不重试，reason=invalid-json）。"""
    queue = uniq("bad-json")
    handler = _Handler()
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler,
        base_delay=0.1, max_delay=0.3, max_retries=2, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        with pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)) as conn:
            conn.channel().basic_publish(
                exchange=DEFAULT_EXCHANGE, routing_key=queue,
                body=b"not-json{{{", properties=pika.BasicProperties(content_type="application/json"),
            )
        import json
        dlq_body = None
        deadline = time.time() + 10
        while time.time() < deadline:
            with pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)) as conn:
                method, props, body = conn.channel().basic_get(queue=consumer.dlq_queue, auto_ack=True)
            if method is not None:
                dlq_body, dlq_props = body, props
                break
            time.sleep(0.3)
        assert dlq_body is not None, "非法 JSON 应进 DLQ"
        assert dlq_props.headers.get("x-dlq-reason") == "invalid-json"
        assert dlq_props.headers.get(RETRY_COUNT_HEADER) == 0
        assert handler.received == [], "非法消息不应进入 handler"
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_consumer_missing_id_to_dlq(publisher: RabbitMQPublisher, redis_manager: RedisManager):
    """缺 event_id/trace_id → 直接进 DLQ（reason=missing-id，无法幂等/追踪）。"""
    queue = uniq("bad-id")
    handler = _Handler()
    consumer = RabbitMQConsumer(
        RABBITMQ_URL, queue, handler,
        base_delay=0.1, max_delay=0.3, max_retries=2, prefetch=1,
    )
    consumer.declare_queue(queue)
    t = threading.Thread(target=consumer.start, daemon=True)
    t.start()
    try:
        with pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)) as conn:
            conn.channel().basic_publish(
                exchange=DEFAULT_EXCHANGE, routing_key=queue,
                body=json.dumps({"event_type": "test.no-id", "payload": {}}),
                properties=pika.BasicProperties(content_type="application/json"),
            )
        deadline = time.time() + 10
        dlq_body = None
        while time.time() < deadline:
            with pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)) as conn:
                method, props, body = conn.channel().basic_get(queue=consumer.dlq_queue, auto_ack=True)
            if method is not None:
                dlq_body, dlq_props = body, props
                break
            time.sleep(0.3)
        assert dlq_body is not None, "缺 event_id/trace_id 应进 DLQ"
        assert dlq_props.headers.get("x-dlq-reason") == "missing-id"
        assert handler.received == []
    finally:
        consumer.stop()
        _cleanup(pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL)), queue, consumer.dlq_queue)


def test_redis_idempotency_degrades_on_failure():
    """Redis 故障 → 幂等检查降级放行（at-least-once，DB 唯一约束兜底），不阻断消费。"""
    class _BrokenRedis:
        class _Client:
            def exists(self, key):  # noqa: ANN001
                raise ConnectionError("Redis down")
            def set(self, key, value, **kwargs):  # noqa: ANN001
                raise ConnectionError("Redis down")
        client = _Client()

    store = RedisIdempotencyStore(_BrokenRedis(), prefix="test")
    assert store.is_processed("e-1") is False, "故障应放行（不误判已处理）"
    store.mark_processed("e-1")  # 标记失败不抛异常
    assert store.is_processed("e-1") is False

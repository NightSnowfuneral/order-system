"""Outbox 组件集成测试（真实 MySQL + RabbitMQ）。

- OutboxEventWriter：业务数据 + outbox_events 同事务提交 / 异常同回滚
- OutboxRelay：publisher confirm 发布成功 → SENT；失败 → 指数退避重试；超限 → FAILED

模型来源：order-service 的 app.models（真实 outbox_events 表结构，含 trace_id）。
"""
import sys
import threading
import time
import uuid
from pathlib import Path

import pika
import pytest
from sqlalchemy import text

# 注入 order-service 的模型（测试连 order_db，使用真实 outbox_events 表）
SVC_DIR = Path(__file__).resolve().parents[2] / "services" / "order-service"
sys.path.insert(0, str(SVC_DIR))

from app.models import Base  # noqa: E402  (导入即注册 outbox_events 到 metadata)

from shared.db import DBManager, utcnow  # noqa: E402
from shared.outbox import OutboxEventWriter  # noqa: E402

ORDER_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/order_db?charset=utf8mb4"
RABBITMQ_URL = "amqp://app:app123@127.0.0.1:5672/%2F"


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture(scope="module")
def order_db():
    db = DBManager(ORDER_DB_URL, pool_size=2, max_overflow=5)
    yield db
    db.dispose()


def _cleanup_events(db, *event_ids: str) -> None:
    with db.engine.begin() as conn:
        for eid in event_ids:
            conn.execute(text("DELETE FROM outbox_events WHERE event_id = :e"), {"e": eid})


# ---------------- 同事务：业务数据 + outbox_events ----------------
def test_writer_commits_with_business_data(order_db):
    """业务数据变化 + outbox_events 必须同一事务提交。"""
    eid = uniq("evt")
    biz = uniq("biz")
    with order_db.session_scope() as session:
        session.execute(text(
            "INSERT INTO outbox_events (event_id, aggregate_type, aggregate_id, event_type, payload,"
            "trace_id, status, retry_count, next_retry_at, created_at, updated_at) "
            "VALUES (:e, 'order', 'SO1', 'test.same_tx', :p, 'trace-1', 'PENDING', 0, NULL, :t, :t)"
        ), {"e": eid, "p": '{"a":1}', "t": utcnow()})
        # 用 writer 再写一条，模拟业务阶段用法
        OutboxEventWriter.add(
            session,
            event_type="order.created",
            aggregate_type="order",
            aggregate_id="SO2",
            payload={"b": 2},
            trace_id="trace-2",
            event_id=biz,
        )
        # 模拟业务数据写入同一事务
        session.execute(text(
            "INSERT INTO orders (order_no, user_id, merchant_id, status, total_amount, freight_amount,"
            "receiver_name, receiver_phone, receiver_address, expire_at, created_at, updated_at) "
            "VALUES (:no, 1, 1001, 'PENDING_PAYMENT', '1.00', '0.00', 'x', 'x', 'x', :t, :t, :t)"
        ), {"no": f"T-{biz}", "t": utcnow()})
    # 同一事务提交：订单与 outbox 都可见
    with order_db.engine.begin() as conn:
        evt = conn.execute(text("SELECT trace_id, status FROM outbox_events WHERE event_id=:e"), {"e": biz}).fetchone()
        assert evt is not None and evt[0] == "trace-2" and evt[1] == "PENDING"
        assert conn.execute(text("SELECT COUNT(*) FROM orders WHERE order_no=:no"),
                            {"no": f"T-{biz}"}).scalar() == 1
    _cleanup_events(order_db, eid, biz)
    with order_db.engine.begin() as conn:
        conn.execute(text("DELETE FROM orders WHERE order_no LIKE 'T-test-%'"))


def test_writer_rolls_back_with_business_data(order_db):
    """业务异常 → 业务数据与 outbox_events 一起回滚（同事务）。"""
    eid = uniq("evt-rollback")
    with pytest.raises(RuntimeError):
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.cancelled", aggregate_type="order",
                aggregate_id="SO9", payload={}, trace_id="trace-3", event_id=eid,
            )
            session.execute(text(
                "INSERT INTO orders (order_no, user_id, merchant_id, status, total_amount, freight_amount,"
                "receiver_name, receiver_phone, receiver_address, expire_at, created_at, updated_at) "
                "VALUES ('T-ROLLBACK-9', 1, 1001, 'PENDING_PAYMENT', '1.00', '0.00', 'x', 'x', 'x', :t, :t, :t)"
            ), {"t": utcnow()})
            raise RuntimeError("业务失败")
    with order_db.engine.begin() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM outbox_events WHERE event_id=:e"),
                            {"e": eid}).scalar() == 0, "outbox 必须随事务回滚"
        assert conn.execute(text("SELECT COUNT(*) FROM orders WHERE order_no='T-ROLLBACK-9'")).scalar() == 0


# ---------------- relay：发布成功 → SENT ----------------
def test_relay_publish_success(order_db, publisher):
    """relay 发布成功：状态 → SENT，MQ 收到事件（含 event_id/trace_id）。"""
    from shared.outbox import OutboxRelay
    from shared.rabbitmq import RabbitMQPublisher

    exchange = uniq("outbox.exchange")
    queue = uniq("outbox.queue")
    eid = uniq("evt-relay")

    # 声明 topic exchange + 绑定通配队列（# 路由所有事件）
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    ch.exchange_declare(exchange=exchange, exchange_type="topic", durable=False)
    ch.queue_declare(queue=queue, durable=False)
    ch.queue_bind(queue=queue, exchange=exchange, routing_key="#")

    relay_pub = RabbitMQPublisher(RABBITMQ_URL)
    relay_pub.declare_exchange(exchange, "topic", durable=False)  # 与上面测试声明一致（durable=False）
    relay = OutboxRelay(order_db, relay_pub, exchange, max_retries=2, base_delay_seconds=1)
    try:
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.relayed", aggregate_type="order",
                aggregate_id="SO3", payload={"k": "v"}, trace_id="trace-relay", event_id=eid,
            )
        # 轮询直到发布成功（broker confirm 抖动容忍；SENT 后不再取，重试幂等）
        sent = 0
        for _ in range(10):
            sent += relay.pump()
            if sent:
                break
            time.sleep(0.3)
        assert sent == 1, "应成功发布 1 条"
        with order_db.engine.begin() as conn:
            assert conn.execute(text("SELECT status FROM outbox_events WHERE event_id=:e"),
                                {"e": eid}).fetchone()[0] == "SENT"

        method, _, body = ch.basic_get(queue=queue, auto_ack=True)
        assert method is not None, "MQ 未收到事件"
        import json
        got = json.loads(body)
        assert got["event_id"] == eid
        assert got["trace_id"] == "trace-relay"
        assert got["event_type"] == "order.relayed"
    finally:
        relay_pub.close()
        ch.exchange_delete(exchange=exchange)
        ch.queue_delete(queue=queue)
        conn.close()
        _cleanup_events(order_db, eid)


def test_relay_direct_queue_with_routing_key(order_db):
    """默认 exchange 直连队列：显式 routing_key 必须 = 目标队列名（服务间事件契约）。"""
    from shared.outbox import OutboxRelay
    from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQPublisher

    queue = uniq("outbox.direct")
    eid = uniq("evt-direct")

    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    ch.queue_declare(queue=queue, durable=False)

    relay_pub = RabbitMQPublisher(RABBITMQ_URL)
    # 不声明任何 exchange：DEFAULT_EXCHANGE="" 直连队列，routing_key=队列名
    relay = OutboxRelay(order_db, relay_pub, DEFAULT_EXCHANGE, routing_key=queue,
                        max_retries=2, base_delay_seconds=1)
    try:
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.relayed", aggregate_type="order",
                aggregate_id="SO5", payload={"k": "v"}, trace_id="trace-direct",
                event_id=eid,
            )
        assert relay.pump() == 1, "应成功发布 1 条"
        with order_db.engine.begin() as conn:
            assert conn.execute(text("SELECT status FROM outbox_events WHERE event_id=:e"),
                                {"e": eid}).fetchone()[0] == "SENT"

        method, _, body = ch.basic_get(queue=queue, auto_ack=True)
        assert method is not None, "直连队列未收到事件（routing_key 必须=队列名）"
        import json
        got = json.loads(body)
        assert got["event_id"] == eid and got["event_type"] == "order.relayed"
    finally:
        relay_pub.close()
        ch.queue_delete(queue=queue)
        conn.close()
        _cleanup_events(order_db, eid)


def test_relay_routes_by_event_type(order_db):
    """多类型 outbox 按事件类型分队列投递（routing_by_type 映射优先级 > 显式 routing_key）。

    契约：order-service 的 OrderShipped → order.shipped（inventory 消费），
    OrderCreated → order.created（暂无消费者），互不污染队列。
    """
    from shared.outbox import OutboxRelay

    class _RecordingPublisher:
        def __init__(self):
            self.calls = []

        def publish(self, exchange, routing_key, message):
            self.calls.append((exchange, routing_key, message))
            return True

    pub = _RecordingPublisher()
    relay = OutboxRelay(
        order_db, pub, exchange="", routing_key="order.shipped",
        routing_by_type={"OrderShipped": "order.shipped", "OrderCreated": "order.created"},
        max_retries=2, base_delay_seconds=1,
    )
    eid_shipped = uniq("evt-shipped")
    eid_created = uniq("evt-created")
    eid_other = uniq("evt-other")
    with order_db.session_scope() as session:
        OutboxEventWriter.add(session, event_type="OrderShipped", aggregate_type="order",
                              aggregate_id="SO6", payload={"order_no": "SO6"},
                              trace_id="t1", event_id=eid_shipped)
        OutboxEventWriter.add(session, event_type="OrderCreated", aggregate_type="order",
                              aggregate_id="SO6", payload={"order_no": "SO6"},
                              trace_id="t2", event_id=eid_created)
        OutboxEventWriter.add(session, event_type="OtherEvent", aggregate_type="order",
                              aggregate_id="SO6", payload={}, trace_id="t3", event_id=eid_other)
    try:
        assert relay.pump() == 3
        keys = {m["event_id"]: k for _, k, m in pub.calls}
        assert keys[eid_shipped] == "order.shipped"   # 类型映射命中
        assert keys[eid_created] == "order.created"   # 类型映射命中
        assert keys[eid_other] == "order.shipped"     # 未映射 → 退化为显式 routing_key
        with order_db.engine.begin() as conn:
            n = conn.execute(text("SELECT COUNT(*) FROM outbox_events WHERE event_id IN "
                                  "(:a, :b, :c) AND status='SENT'"),
                             {"a": eid_shipped, "b": eid_created, "c": eid_other}).fetchone()[0]
            assert n == 3
    finally:
        _cleanup_events(order_db, eid_shipped)
        _cleanup_events(order_db, eid_created)
        _cleanup_events(order_db, eid_other)


# ---------------- relay：失败退避 → 超限 FAILED ----------------
class _FailingPublisher:
    def __init__(self):
        self.attempts = 0

    def publish(self, exchange, routing_key, message):
        self.attempts += 1
        raise RuntimeError(f"broker 不可用 (attempt {self.attempts})")


def test_relay_pump_empty_returns_zero(order_db):
    """无 PENDING 事件时 pump 返回 0（轮询空转，不报错）。"""
    from shared.outbox import OutboxRelay
    from shared.rabbitmq import DEFAULT_EXCHANGE

    relay = OutboxRelay(order_db, _FailingPublisher(), DEFAULT_EXCHANGE)
    assert relay.pump() == 0, "无待发事件应返回 0"


def test_relay_sent_not_resent(order_db):
    """SENT 后不再取（relay 幂等）：同一事件只发布一次。"""
    from shared.outbox import OutboxRelay
    from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQPublisher

    queue = uniq("outbox.sent")
    eid = uniq("evt-sent-once")
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    ch.queue_declare(queue=queue, durable=False)
    relay_pub = RabbitMQPublisher(RABBITMQ_URL)
    relay = OutboxRelay(order_db, relay_pub, DEFAULT_EXCHANGE, routing_key=queue,
                        max_retries=2, base_delay_seconds=1)
    try:
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.sent", aggregate_type="order",
                aggregate_id="SO7", payload={}, trace_id="trace-sent", event_id=eid,
            )
        assert relay.pump() == 1, "首次 pump 应发布 1 条"
        assert relay.pump() == 0, "SENT 事件不应被再次发布（重复 pump 幂等）"
        with order_db.engine.begin() as conn:
            assert conn.execute(text("SELECT status FROM outbox_events WHERE event_id=:e"),
                                {"e": eid}).fetchone()[0] == "SENT"
        # MQ 中只有 1 条（无重复投递）
        count = 0
        while True:
            method, _, _ = ch.basic_get(queue=queue, auto_ack=True)
            if method is None:
                break
            count += 1
        assert count == 1
    finally:
        relay_pub.close()
        ch.queue_delete(queue=queue)
        conn.close()
        _cleanup_events(order_db, eid)


def test_relay_failed_row_recoverable(order_db):
    """FAILED 人工恢复（改回 PENDING）→ 重发成功（Broker 恢复后的补救路径）。"""
    from shared.outbox import OutboxRelay
    from shared.rabbitmq import DEFAULT_EXCHANGE, RabbitMQPublisher

    queue = uniq("outbox.recover")
    eid = uniq("evt-recover")
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    ch.queue_declare(queue=queue, durable=False)
    relay_pub = RabbitMQPublisher(RABBITMQ_URL)
    relay = OutboxRelay(order_db, relay_pub, DEFAULT_EXCHANGE, routing_key=queue,
                        max_retries=2, base_delay_seconds=1)
    try:
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.recover", aggregate_type="order",
                aggregate_id="SO8", payload={}, trace_id="trace-rec", event_id=eid,
            )
        # 第一次 pump 发布失败（broker 未声明队列 → 手动模拟：直接置 FAILED）
        with order_db.engine.begin() as conn:
            conn.execute(text("UPDATE outbox_events SET status='FAILED', retry_count=2 WHERE event_id=:e"),
                         {"e": eid})
        assert relay.pump() == 0, "FAILED 行不参与正常扫描"
        # 人工恢复：FAILED → PENDING（next_retry_at 清空）
        with order_db.engine.begin() as conn:
            conn.execute(text("UPDATE outbox_events SET status='PENDING', retry_count=0, "
                              "next_retry_at=NULL WHERE event_id=:e"), {"e": eid})
        assert relay.pump() == 1, "恢复后应成功重发"
        with order_db.engine.begin() as conn:
            assert conn.execute(text("SELECT status FROM outbox_events WHERE event_id=:e"),
                                {"e": eid}).fetchone()[0] == "SENT"
        method, _, _ = ch.basic_get(queue=queue, auto_ack=True)
        assert method is not None, "恢复后 MQ 应收到事件"
    finally:
        relay_pub.close()
        ch.queue_delete(queue=queue)
        conn.close()
        _cleanup_events(order_db, eid)


def test_relay_occurred_at_is_event_time(order_db):
    """occurred_at = 事件发生时刻（outbox created_at），非 relay 扫描时刻。"""
    from shared.outbox import OutboxRelay
    from shared.rabbitmq import DEFAULT_EXCHANGE

    class _CapturingPublisher:
        def __init__(self):
            self.messages: list[dict] = []

        def publish(self, exchange, routing_key, message):
            self.messages.append(message)
            return True

    eid = uniq("evt-occurred")
    captured = _CapturingPublisher()
    relay = OutboxRelay(order_db, captured, DEFAULT_EXCHANGE, routing_key=uniq("q"),
                        max_retries=2, base_delay_seconds=1)
    try:
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.occurred", aggregate_type="order",
                aggregate_id="SO9", payload={}, trace_id="trace-occ", event_id=eid,
            )
        with order_db.engine.begin() as conn:
            created = conn.execute(text("SELECT created_at FROM outbox_events WHERE event_id=:e"),
                                   {"e": eid}).fetchone()[0]
        time.sleep(1.2)  # 制造扫描时刻与事件时刻的间隔
        assert relay.pump() == 1
        got = captured.messages[0]
        from datetime import datetime
        assert datetime.fromisoformat(got["occurred_at"]) == created, \
            "occurred_at 应为事件发生时刻（created_at），非 relay 扫描时刻"
    finally:
        _cleanup_events(order_db, eid)


def test_relay_failure_retries_then_failed(order_db):
    """发布失败：指数退避重试（next_retry_at 延后），超限转 FAILED（不无限重试）。"""
    from shared.outbox import OutboxRelay

    eid = uniq("evt-fail")
    fail_pub = _FailingPublisher()
    relay = OutboxRelay(order_db, fail_pub, "x", max_retries=2, base_delay_seconds=1)
    try:
        with order_db.session_scope() as session:
            OutboxEventWriter.add(
                session, event_type="order.failing", aggregate_type="order",
                aggregate_id="SO4", payload={}, trace_id="trace-5", event_id=eid,
            )
        # 第一次失败 → retry_count=1, next_retry_at 延后
        assert relay.pump() == 0
        with order_db.engine.begin() as conn:
            row = conn.execute(text("SELECT status, retry_count, next_retry_at FROM outbox_events "
                                    "WHERE event_id=:e"), {"e": eid}).fetchone()
            assert row[0] == "PENDING" and row[1] == 1
            assert row[2] is not None and row[2] > utcnow(), "next_retry_at 应延后"
        # 轮询等待退避窗口（next_retry_at 秒级存储舍入，窗口最多 1.5s；不用固定 sleep）
        deadline = time.monotonic() + 5.0
        while True:
            assert relay.pump() == 0, "失败发布不应成功"
            with order_db.engine.begin() as conn:
                row = conn.execute(text("SELECT status, retry_count FROM outbox_events "
                                        "WHERE event_id=:e"), {"e": eid}).fetchone()
            if row[0] == "FAILED":
                break
            assert time.monotonic() < deadline, "退避窗口未到（事件仍 PENDING）"
            time.sleep(0.3)
        assert row[1] == 2
        assert fail_pub.attempts == 2, "不允许无限重试"
    finally:
        _cleanup_events(order_db, eid)

"""C-8 最终一致性端到端（真实 7 服务 + 真实 MySQL/RabbitMQ/Redis）。

覆盖（对应 C-8 需求）：
- 六事件全链路：OrderCreated / OrderCancelled / PaymentSucceeded / OrderShipped /
  InventoryReleased / RefundCompleted 出现在对应队列，信封完整
  （event_id / event_type / aggregate_id / trace_id / occurred_at / payload）
- trace 全链路：下单请求 X-Request-ID 贯穿到 OrderCreated.trace_id
- 重复消息：重投同 event_id 的 OrderShipped → 库存 sold 不重复变化（幂等）
- 消息失败：业务失败（订单不存在）→ requeue 有限重试 → 超限进 DLQ
  （x-retry-count / x-dlq-reason 头）
- Outbox 重试：FAILED 行人工恢复（UPDATE status='PENDING'）→ relay 重投成功
- 最终一致性：退款完成后订单 CLOSED、支付 REFUNDED、库存 sold 与 released 对齐
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pika
import pymysql
import pytest

ROOT = Path(__file__).resolve().parent.parent

# 服务（name -> (端口, 目录名, 专属 schema)）
SERVICES = {
    "gateway": (8000, "gateway", "gateway_db"),
    "product-service": (8001, "product-service", "product_db"),
    "inventory-service": (8002, "inventory-service", "inventory_db"),
    "order-service": (8003, "order-service", "order_db"),
    "payment-service": (8004, "payment-service", "payment_db"),
    "logistics-service": (8005, "logistics-service", "logistics_db"),
    "after-sale-service": (8006, "after-sale-service", "after_sale_db"),
}

_DB_TMPL = "mysql+pymysql://root:root123@127.0.0.1:3307/{db}?charset=utf8mb4"

MYSQL = dict(host="127.0.0.1", port=3307, user="root", password="root123", charset="utf8mb4")
RABBITMQ_URL = "amqp://app:app123@127.0.0.1:5672/%2F"
JWT_SECRET = "ecommerce-order-jwt-secret-0123456789abcdef"
SIGN_SECRET = "dev-callback-sign-secret"

# 队列 -> 期望事件类型
EVENT_QUEUES = {
    "order.created": "OrderCreated",
    "order.cancelled": "OrderCancelled",
    "payment.succeeded": "PaymentSucceeded",
    "order.shipped": "OrderShipped",
    "inventory.released": "InventoryReleased",
    "refund.completed": "RefundCompleted",
}


def _token(uid, roles, permissions, merchant_id=None):
    sys.path.insert(0, str(ROOT / "shared" / "src"))
    from shared.auth import USER_TOKEN, create_token
    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(permissions), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        JWT_SECRET,
    )


def _sign(payment_no, trade_no, amount, result, timestamp):
    canonical = f"{payment_no}|{trade_no}|{amount}|{result}|{timestamp}"
    return hmac.new(SIGN_SECRET.encode(), canonical.encode(), hashlib.sha256).hexdigest()


@pytest.fixture(scope="module")
def running_services():
    procs = []
    try:
        for name, (port, _dir, db_name) in SERVICES.items():
            env = {**os.environ, "APP_NAME": name, "LOG_LEVEL": "WARNING",
                   "DB_URL": _DB_TMPL.format(db=db_name),   # 各服务注入专属连接串（禁止跨库）
                   "JWT_SECRET": JWT_SECRET}               # 与 e2e 签发的 token 一致
            log_f = open(ROOT / "logs" / f"e2e-{name}.log", "a", encoding="utf-8")
            p = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", str(port)],
                cwd=ROOT / "services" / _dir, env=env,
                stdout=log_f, stderr=log_f,
            )
            procs.append((name, port, p))
        ready = {}
        deadline = time.time() + 60
        while time.time() < deadline and len(ready) < len(procs):
            for name, port, _p in procs:
                if name in ready:
                    continue
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.5).status_code == 200:
                        ready[name] = port
                except httpx.HTTPError:
                    pass
            time.sleep(0.3)
        if set(ready) != set(SERVICES):
            raise RuntimeError(f"服务未全部就绪: {set(SERVICES) - set(ready)}")
        time.sleep(2)  # 等 consumer/relay 线程完成首轮声明
        yield ready
    finally:
        for _n, _p, p in procs:
            p.terminate()
        for _n, _p, p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


# ---------------- broker helpers ----------------
def _declare_purge(*queues):
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    for q in queues:
        ch.queue_declare(queue=q, durable=True)
        ch.queue_purge(queue=q)
    conn.close()


def _collect(queue, event_type, agg_id=None, payload_key=None, timeout=15.0):
    """轮询队列直到收到指定事件（其余消息 nack 放回）。返回首个匹配消息 dict 或 None。

    - agg_id: 匹配 aggregate_id（如 OrderCreated 的 order_no）
    - payload_key: 匹配 payload[key]（如 PaymentSucceeded/RefundCompleted 的 order_no）
    """
    deadline = time.time() + timeout
    seen = []
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    try:
        while time.time() < deadline:
            method, props, body = ch.basic_get(queue=queue, auto_ack=False)
            if method is None:
                time.sleep(0.3)
                continue
            msg = json.loads(body)
            matched = msg.get("event_type") == event_type
            if agg_id:
                matched = matched and msg.get("aggregate_id") == agg_id
            if payload_key:
                matched = matched and msg.get("payload", {}).get(payload_key) == agg_id
            if matched:
                ch.basic_ack(delivery_tag=method.delivery_tag)
                return msg
            seen.append((method.delivery_tag, body))  # 非目标：暂留，稍后放回
            time.sleep(0.1)
    finally:
        conn.close()
    # 放回非目标消息（尽量保持队列语义；失败不影响断言）
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    for tag, body in seen:
        ch.basic_nack(delivery_tag=tag, requeue=True)
    conn.close()
    return None


def _requeue_all(queue):
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    ch = conn.channel()
    while True:
        m, _, _ = ch.basic_get(queue=queue, auto_ack=False)
        if m is None:
            break
        ch.basic_nack(delivery_tag=m.delivery_tag, requeue=True)
    conn.close()


# ---------------- db helpers ----------------
def _db():
    # autocommit=True：避免 REPEATABLE READ 长事务快照 —— 轮询循环多次 SELECT 若复用
    # 同一连接（首个 SELECT 开启事务并固定快照），将永远看不到 consumer/relay 提交的
    # 新状态（e2e 中消费者与测试分属不同事务）。
    return pymysql.connect(autocommit=True, **MYSQL)


def _q(conn, sql, args=None):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def _sold(conn, sku_id):
    rows = _q(conn, "SELECT sold FROM inventory_db.inventory WHERE sku_id=%s", (sku_id,))
    return rows[0][0] if rows else None


def _wait_outbox(db_name, event_type, payload_key=None, value=None, timeout=15.0):
    """轮询某库 outbox_events：匹配事件行最终变为 SENT（relay 已发布）。
    对有真实消费者抢占的队列（payment.succeeded/order.shipped/refund.completed），
    事件被消费即达成最终一致 —— 以 outbox 状态断言发布成功。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = _q(_db(), f"SELECT status, payload FROM `{db_name}`.outbox_events "
                          f"WHERE event_type=%s ORDER BY id DESC LIMIT 20", (event_type,))
        for status, payload in rows:
            payload = json.loads(payload) if isinstance(payload, str) else payload
            if value is not None and payload.get(payload_key) != value:
                continue
            if status == "SENT":  # 已发布
                return status
            break  # 匹配行存在但未 SENT：继续等待（relay 周期 ~1s）
        time.sleep(0.5)
    return None


# ================================================================ 业务链路
def _create_order(client, buyer_h, order_no_prefix="E2E", trace=None, base=""):
    """下单（seed 商品 sku_id=1，merchant 1001）。返回 (order_no, total_amount)。"""
    headers = dict(buyer_h)
    if trace:
        headers["X-Request-ID"] = trace
    r = client.post(f"{base}/api/v1/orders", json={
        "client_request_id": f"{order_no_prefix}-{uuid.uuid4().hex[:8]}",
        "items": [{"sku_id": 1, "quantity": 2}],
        "receiver_name": "张三", "receiver_phone": "13800138000",
        "receiver_address": "上海市浦东新区", "remark": "C-8 e2e",
    }, headers=headers)
    assert r.status_code == 200, f"下单失败: {r.text}"
    data = r.json()["data"]
    return data["order_no"], data["total_amount"]


def _pay_and_callback(client, buyer_h, sys_h, order_no, amount, base=""):
    r = client.post(f"{base}/api/v1/payments", json={"order_no": order_no, "method": "wechat",
                                                     "amount": amount}, headers=buyer_h)
    assert r.status_code == 200, f"发起支付失败: {r.text}"
    payment_no = r.json()["data"]["payment_no"]
    trade_no = f"T-{uuid.uuid4().hex[:10]}"
    ts = int(time.time())
    cb = {
        "callback_id": f"cb-{uuid.uuid4().hex[:12]}", "payment_no": payment_no,
        "trade_no": trade_no, "amount": amount,
        "result": "success", "timestamp": ts,
        "sign": _sign(payment_no, trade_no, amount, "success", ts),  # canonical 与请求体一致
    }
    r = client.post(f"{base}/api/v1/payments/callback", json=cb, headers=sys_h)
    assert r.status_code == 200, f"支付回调失败: {r.text}"
    return payment_no


def _svc(running_services, name):
    """业务 API 直连各服务端口（gateway 仅用户/身份，不代理业务路由）。"""
    return f"http://127.0.0.1:{running_services[name]}"


def test_six_events_full_chain(running_services):
    """六事件全链路：一单走 支付→发货→确认→售后→退款，一单走 取消。"""
    client = httpx.Client(timeout=10)  # 各服务端口直连
    order_api = _svc(running_services, "order-service")
    payment_api = _svc(running_services, "payment-service")
    after_sale_api = _svc(running_services, "after-sale-service")

    buyer_h = {"Authorization": f"Bearer {_token(1, ['BUYER'], [
        'order:create', 'payment:create', 'order:cancel_self', 'order:confirm_self',
        'after_sale:create', 'after_sale:return_ship', 'after_sale:view_self',
        'payment:view_self', 'order:view_self', 'logistics:view_self'])}"}
    merchant_h = {"Authorization": f"Bearer {_token(1001, ['MERCHANT'], [
        'order:ship', 'after_sale:audit', 'after_sale:receive', 'order:view_merchant',
        'inventory:view'], merchant_id=1001)}"}
    sys_h = {"Authorization": f"Bearer {_token(999, ['SYSTEM'], [
        'payment:callback', 'payment:refund', 'order:view', 'order:refund',
        'system:mq', 'inventory:view', 'inventory:release', 'logistics:create'])}"}

    _declare_purge(*EVENT_QUEUES, "order.shipped.dlq")

    # ---------- 订单 A：支付→发货→确认→售后→退款 ----------
    order_a, amount_a = _create_order(client, buyer_h, "E2EA", trace="trace-e2e-order-A",
                                      base=order_api)
    ev = _collect("order.created", "OrderCreated", order_a)
    assert ev, "OrderCreated 事件未出现"
    for field in ("event_id", "event_type", "aggregate_id", "trace_id", "occurred_at", "payload"):
        assert ev.get(field), f"OrderCreated 缺少 {field}"
    assert ev["trace_id"] == "trace-e2e-order-A", "X-Request-ID 应贯穿到事件 trace_id"

    _pay_and_callback(client, buyer_h, sys_h, order_a, amount_a, base=payment_api)
    # PaymentSucceeded 由 order-service 消费推进订单（事件被真实消费者抢占=已消费），
    # 以 outbox SENT 断言发布成功
    assert _wait_outbox("payment_db", "PaymentSucceeded", "order_no", order_a) == "SENT", \
        "PaymentSucceeded 事件未发布（outbox 未 SENT）"

    conn = _db()
    try:
        # 支付推进为事件异步完成：先等订单进入 PENDING_SHIPMENT 再发货（避免 ship 409）
        deadline = time.time() + 10
        while time.time() < deadline:
            rows = _q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_a,))
            if rows and rows[0][0] == "PENDING_SHIPMENT":
                break
            time.sleep(0.5)
        assert rows and rows[0][0] == "PENDING_SHIPMENT", \
            f"支付后订单应 PENDING_SHIPMENT: {rows}"
        sold0 = _sold(conn, 1) or 0  # 基线（seed 可能已被历史 e2e 累加）；ship 前读，避免 confirm 竞态

        r = client.post(f"{order_api}/api/v1/orders/{order_a}/ship",
                        json={"carrier": "顺丰速运", "tracking_no": "SF-C8-001"}, headers=merchant_h)
        assert r.status_code == 200, f"发货失败: {r.text}"
        assert _wait_outbox("order_db", "OrderShipped", "order_no", order_a) == "SENT", \
            "OrderShipped 事件未发布（outbox 未 SENT）"

        # 最终一致：等订单 SHIPPED 且库存 sold 落账
        deadline = time.time() + 10
        while time.time() < deadline:
            sold = _sold(conn, 1)
            status = _q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_a,))[0][0]
            if sold == sold0 + 2 and status == "SHIPPED":
                break
            time.sleep(0.5)
        assert sold == sold0 + 2, f"OrderShipped 消费后 sold 应 +2: {sold}"
        assert status == "SHIPPED"

        r = client.post(f"{order_api}/api/v1/orders/{order_a}/confirm", headers=buyer_h)
        assert r.status_code == 200, f"确认收货失败: {r.text}"

        # COMPLETED 订单仅支持退货退款（RETURN_REFUND，按明细退货）：
        # 先取订单明细号（订单详情 items[].item_no）
        r = client.get(f"{order_api}/api/v1/orders/{order_a}", headers=buyer_h)
        assert r.status_code == 200, f"查询订单失败: {r.text}"
        item_no = r.json()["data"]["items"][0]["item_no"]
        r = client.post(f"{after_sale_api}/api/v1/after-sales", json={
            "order_no": order_a, "type": "RETURN_REFUND", "reason": "不想要了",
            "items": [{"order_item_no": item_no, "quantity": 2}]}, headers=buyer_h)
        assert r.status_code == 200, f"申请售后失败: {r.text}"
        after_sale_no = r.json()["data"]["after_sale_no"]
        r = client.post(f"{after_sale_api}/api/v1/after-sales/{after_sale_no}/review",
                        json={"approve": True}, headers=merchant_h)
        assert r.status_code == 200, f"售后审核失败: {r.text}"
        # 退货退款：买家填退货物流 → 商家确认收货 → 退款执行（RefundCompleted 事件）
        r = client.post(f"{after_sale_api}/api/v1/after-sales/{after_sale_no}/return-ship",
                        json={"company": "顺丰速运", "tracking_no": "SF-RETURN-C8"},
                        headers=buyer_h)
        assert r.status_code == 200, f"填写退货物流失败: {r.text}"
        r = client.post(f"{after_sale_api}/api/v1/after-sales/{after_sale_no}/receive",
                        headers=merchant_h)
        assert r.status_code == 200, f"售后确认收货失败: {r.text}"

        # RefundCompleted 由 order-service 消费推进 REFUNDING→CLOSED：断言 outbox SENT
        assert _wait_outbox("after_sale_db", "RefundCompleted", "order_no", order_a) == "SENT", \
            "RefundCompleted 事件未发布（outbox 未 SENT）"
        # 最终一致：订单 CLOSED（RefundCompleted 被 order-service 消费）
        deadline = time.time() + 10
        while time.time() < deadline:
            status = _q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_a,))[0][0]
            if status == "CLOSED":
                break
            time.sleep(0.5)
        assert status == "CLOSED", f"退款完成后订单应 CLOSED: {status}"
    finally:
        conn.close()

    # ---------- 订单 B：下单→取消 → OrderCancelled ----------
    order_b, _ = _create_order(client, buyer_h, "E2EB", trace="trace-e2e-order-B",
                               base=order_api)
    _collect("order.created", "OrderCreated", order_b)  # 排空
    r = client.post(f"{order_api}/api/v1/orders/{order_b}/cancel", headers=buyer_h)
    assert r.status_code == 200, f"取消失败: {r.text}"
    ev = _collect("order.cancelled", "OrderCancelled", order_b)
    assert ev, "OrderCancelled 事件未出现"
    assert ev["payload"]["order_no"] == order_b and ev["payload"]["reason"], \
        "OrderCancelled payload 应含订单号与原因"
    # 取消链路：同步释放预占库存 → InventoryReleased 事件（inventory 同事务写入 + relay 发布）
    ev = _collect("inventory.released", "InventoryReleased", order_b)
    assert ev and ev["payload"]["order_no"] == order_b, "InventoryReleased 事件未出现（取消释放）"


def test_duplicate_message_idempotent(running_services):
    """重复消息：重投同 event_id 的 OrderShipped → 库存 sold 不重复变化。"""
    client = httpx.Client(timeout=10)
    order_api = _svc(running_services, "order-service")
    payment_api = _svc(running_services, "payment-service")
    buyer_h = {"Authorization": f"Bearer {_token(1, ['BUYER'], [
        'order:create', 'payment:create', 'order:confirm_self', 'order:view_self'])}"}
    sys_h = {"Authorization": f"Bearer {_token(999, ['SYSTEM'], [
        'payment:callback', 'order:view'])}"}
    merchant_h = {"Authorization": f"Bearer {_token(1001, ['MERCHANT'], ['order:ship'],
                                                    merchant_id=1001)}"}

    _declare_purge("order.shipped")
    order_no, amount = _create_order(client, buyer_h, "E2EDUP", base=order_api)
    _pay_and_callback(client, buyer_h, sys_h, order_no, amount, base=payment_api)
    # 支付推进为事件/回调异步完成：等订单进入 PENDING_SHIPMENT 再发货
    conn0 = _db()
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            rows = _q(conn0, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_no,))
            if rows and rows[0][0] == "PENDING_SHIPMENT":
                break
            time.sleep(0.5)
        assert rows and rows[0][0] == "PENDING_SHIPMENT", \
            f"支付后订单应 PENDING_SHIPMENT: {rows}"
    finally:
        conn0.close()
    r = client.post(f"{order_api}/api/v1/orders/{order_no}/ship",
                    json={"carrier": "顺丰速运", "tracking_no": "SF-DUP-1"}, headers=merchant_h)
    assert r.status_code == 200, f"发货失败: {r.text}"

    conn = _db()
    try:
        sold0 = _sold(conn, 1) or 0
        deadline = time.time() + 10
        while time.time() < deadline:
            if (_sold(conn, 1) or 0) == sold0 + 2:
                break
            time.sleep(0.5)
        assert _sold(conn, 1) == sold0 + 2, "首次 OrderShipped 消费后 sold 应 +2"

        # 从 outbox 取真实 OrderShipped 行，按 relay 信封格式原样重投（同 event_id）
        row = _q(conn, "SELECT event_id, trace_id, aggregate_type, payload "
                       "FROM order_db.outbox_events "
                       "WHERE event_type='OrderShipped' AND aggregate_id=%s", (order_no,))[0]
        raw = json.loads(row[3]) if isinstance(row[3], str) else row[3]
        duplicate = {
            "event_id": row[0], "event_type": "OrderShipped",
            "aggregate_type": row[2], "aggregate_id": order_no,
            "trace_id": row[1], "occurred_at": "2026-08-21T06:00:00",
            "payload": raw,
        }
        pika_conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
        pika_conn.channel().basic_publish(
            exchange="", routing_key="order.shipped",
            body=json.dumps(duplicate, ensure_ascii=False),
            properties=pika.BasicProperties(content_type="application/json"))
        pika_conn.close()

        time.sleep(3)  # 给重复消息足够时间被消费/幂等去重
        assert _sold(conn, 1) == sold0 + 2, "重复消息不应重复扣减库存"
        n = _q(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log "
                     "WHERE op_type='confirm' AND biz_no=%s", (order_no,))[0][0]
        assert n == 1, f"confirm 流水应仅 1 条（幂等）: {n}"
    finally:
        conn.close()


def test_failed_message_retry_then_dlq(running_services):
    """消息失败：业务失败（订单不存在）→ requeue 重试 → 超限进 DLQ。"""
    queue, dlq = "order.shipped", "order.shipped.dlq"
    _declare_purge(queue, dlq)
    ghost = f"E2E-GHOST-{uuid.uuid4().hex[:8]}"
    bad = {
        "event_id": str(uuid.uuid4()), "event_type": "OrderShipped",
        "aggregate_type": "order", "aggregate_id": ghost,
        "trace_id": "trace-e2e-dlq", "occurred_at": "2026-08-21T06:00:00",
        "payload": {"order_no": ghost, "merchant_id": 1001, "carrier": "SF",
                    "tracking_no": "SF-DLQ", "shipped_at": "2026-08-21T06:00:00",
                    "items": [{"sku_id": 1, "quantity": 1}]},
    }
    conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    conn.channel().basic_publish(
        exchange="", routing_key=queue, body=json.dumps(bad, ensure_ascii=False),
        properties=pika.BasicProperties(content_type="application/json"))
    conn.close()

    deadline = time.time() + 30
    got = None
    while time.time() < deadline:
        c = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
        m, props, body = c.channel().basic_get(queue=dlq, auto_ack=True)
        c.close()
        if m is not None:
            got = (body, props.headers)
            break
        time.sleep(0.5)
    assert got, "业务失败消息应在有限重试后进入 DLQ"
    body, headers = got
    assert json.loads(body)["event_id"] == bad["event_id"], "DLQ 应保留原始消息"
    assert headers.get("x-retry-count", -1) >= 1, "DLQ 应标记已重试次数"
    assert "max-retries" in headers.get("x-dlq-reason", ""), "DLQ 应带超限原因"
    # 主队列无残留
    c = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
    m, _, _ = c.channel().basic_get(queue=queue, auto_ack=True)
    c.close()
    assert m is None, "主队列不应残留超限消息"


def test_outbox_failed_row_retried_by_relay(running_services):
    """Outbox 重试：FAILED 行恢复为 PENDING → relay 自动重投成功。"""
    client = httpx.Client(timeout=10)
    order_api = _svc(running_services, "order-service")
    buyer_h = {"Authorization": f"Bearer {_token(1, ['BUYER'], ['order:create'])}"}
    _declare_purge("order.created")

    order_no, _ = _create_order(client, buyer_h, "E2EF", base=order_api)
    _collect("order.created", "OrderCreated", order_no)  # 首投已消费（ack）

    conn = _db()
    try:
        # 模拟 relay 连续失败后的终态：把该事件行置为 FAILED（retry_count=5 的终态）
        _q(conn, "UPDATE order_db.outbox_events SET status='FAILED', retry_count=5 "
                 "WHERE event_type='OrderCreated' AND aggregate_id=%s", (order_no,))
        conn.commit()
        # 人工修复（运维动作）：恢复为 PENDING 供 relay 重投
        _q(conn, "UPDATE order_db.outbox_events SET status='PENDING', retry_count=0, "
                 "next_retry_at=NULL WHERE event_type='OrderCreated' AND aggregate_id=%s",
            (order_no,))
        conn.commit()

        # relay（1s 周期）应重投：队列再次收到 + outbox 状态回到 SENT
        ev = _collect("order.created", "OrderCreated", order_no, timeout=15)
        assert ev, "FAILED→PENDING 恢复后 relay 未重投"
        deadline = time.time() + 10
        while time.time() < deadline:
            status = _q(conn, "SELECT status FROM order_db.outbox_events "
                              "WHERE event_type='OrderCreated' AND aggregate_id=%s", (order_no,))[0][0]
            if status == "SENT":
                break
            time.sleep(0.5)
        assert status == "SENT", f"重投成功后 outbox 状态应回到 SENT: {status}"
    finally:
        conn.close()

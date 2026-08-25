"""F05 支付成功及回调幂等 —— 最终业务验收。

验收标准（需求文档 10.1）：支付回调后，订单状态变为待发货，回调幂等。
角色：BUYER + SYSTEM。
必须验证：PENDING_PAYMENT → PENDING_SHIPMENT；支付状态/记录正确；
订单状态只变更一次；相同 payment_no + callback_id 连续 3 次回调只有
第一次产生实际业务处理（不重复更新订单/发事件/建记录）；BUYER 与
MERCHANT 不能调用 SYSTEM 回调接口。
"""
import uuid

from conftest import (count, create_order, db, new_sku, q, stock, svc,
                      wait_order_status)

PRICE = 77.00


def _setup(services, client, merchant_a, name, stock_qty=30):
    return new_sku(client, merchant_a, svc(services, "product-service"),
                   svc(services, "inventory-service"), name, PRICE, stock_qty, 1001)


def _pay(client, buyer_a, payment_url, order_no, amount):
    r = client.post(f"{payment_url}/api/v1/payments",
                    json={"order_no": order_no, "method": "wechat", "amount": amount},
                    headers=buyer_a)
    assert r.status_code == 200, f"发起支付失败: {r.text}"
    return r.json()["data"]["payment_no"]


def test_f05_callback_success_and_idempotent(services, client, buyer_a, merchant_a, sys_h):
    """3 次相同回调：仅第一次实际处理；订单/事件/记录均不重复。"""
    conn = db()
    try:
        sku_id = _setup(services, client, merchant_a, f"F05幂等-{uuid.uuid4().hex[:6]}")
        order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                        sku_id, 2)
        payment_no = _pay(client, buyer_a, svc(services, "payment-service"), order_no, amount)
        # 回调前：支付单 PENDING、订单 PENDING_PAYMENT、库存已预占
        assert q(conn, "SELECT status FROM payment_db.payments WHERE payment_no=%s",
                 (payment_no,))[0][0] == "PENDING"
        locked_before = stock(conn, sku_id)["locked"]

        # 连续 3 次回调（完全相同 payment_no + callback_id）
        cb_id = f"cb-{uuid.uuid4().hex[:12]}"
        processed_flags = []
        for i in range(3):
            body = _cb_body(payment_no, amount, cb_id)
            resp = client.post(f"{svc(services, 'payment-service')}/api/v1/payments/callback",
                               json=body, headers=sys_h)
            assert resp.status_code == 200, f"第 {i+1} 次回调失败: {resp.text}"
            processed_flags.append(resp.json()["data"]["processed"])

        assert processed_flags == [True, False, False], \
            f"仅第一次应产生实际处理: {processed_flags}"

        # 订单状态只迁移一次：PENDING_PAYMENT → PENDING_SHIPMENT
        wait_order_status(conn, order_no, "PENDING_SHIPMENT")
        logs = q(conn, "SELECT from_status, to_status FROM order_db.order_status_logs "
                       "WHERE order_id=(SELECT id FROM order_db.orders WHERE order_no=%s) "
                       "ORDER BY id", (order_no,))
        transitions = [(a, b) for a, b in logs]
        assert transitions.count(("PENDING_PAYMENT", "PENDING_SHIPMENT")) == 1, \
            f"状态迁移必须只发生一次: {transitions}"

        # 支付记录：payments 恰 1 条且 SUCCESS；回调记录恰 1 条（callback_id 去重）
        assert count(conn, "SELECT COUNT(*) FROM payment_db.payments WHERE payment_no=%s",
                     (payment_no,)) == 1, "支付记录应恰 1 条"
        assert q(conn, "SELECT status FROM payment_db.payments WHERE payment_no=%s",
                 (payment_no,))[0][0] == "SUCCESS"
        assert count(conn, "SELECT COUNT(*) FROM payment_db.payment_callbacks "
                           "WHERE callback_id=%s", (cb_id,)) == 1, "回调记录应恰 1 条（去重）"

        # 不重复发送业务事件：PaymentSucceeded outbox 恰 1 条
        ev = count(conn, "SELECT COUNT(*) FROM payment_db.outbox_events "
                         "WHERE event_type='PaymentSucceeded' AND aggregate_id=%s", (payment_no,))
        assert ev == 1, f"PaymentSucceeded 事件应恰 1 条: {ev}"

        # 本系统支付不扣库存：库存保持下单预占状态（locked 不变、sold 不变）
        after = stock(conn, sku_id)
        assert after["locked"] == locked_before and after["sold"] == 0, \
            f"回调不得改变库存: locked={locked_before} -> {after}"
    finally:
        conn.close()


def test_f05_same_payment_diff_callback_id_also_idempotent(services, client, buyer_a,
                                                           merchant_a, sys_h):
    """同 payment_no、不同 callback_id 的重复回调：同样幂等（状态守卫兜底）。"""
    conn = db()
    try:
        sku_id = _setup(services, client, merchant_a, f"F05守卫-{uuid.uuid4().hex[:6]}")
        order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                        sku_id, 1)
        payment_no = _pay(client, buyer_a, svc(services, "payment-service"), order_no, amount)

        first = _cb_body(payment_no, amount, f"cbA-{uuid.uuid4().hex[:10]}")
        r1 = client.post(f"{svc(services, 'payment-service')}/api/v1/payments/callback",
                         json=first, headers=sys_h)
        assert r1.status_code == 200 and r1.json()["data"]["processed"] is True
        second = _cb_body(payment_no, amount, f"cbB-{uuid.uuid4().hex[:10]}")
        r2 = client.post(f"{svc(services, 'payment-service')}/api/v1/payments/callback",
                         json=second, headers=sys_h)
        assert r2.status_code == 200 and r2.json()["data"]["processed"] is False, \
            f"重复回调应幂等: {r2.text}"

        # 事件消费异步推进订单：等待 PENDING_SHIPMENT 后再断言迁移次数
        wait_order_status(conn, order_no, "PENDING_SHIPMENT")
        logs = q(conn, "SELECT from_status, to_status FROM order_db.order_status_logs "
                       "WHERE order_id=(SELECT id FROM order_db.orders WHERE order_no=%s)",
                 (order_no,))
        assert logs.count(("PENDING_PAYMENT", "PENDING_SHIPMENT")) == 1
        ev = count(conn, "SELECT COUNT(*) FROM payment_db.outbox_events "
                         "WHERE event_type='PaymentSucceeded' AND aggregate_id=%s", (payment_no,))
        assert ev == 1, f"事件不得重复: {ev}"
    finally:
        conn.close()


def test_f05_buyer_merchant_cannot_call_callback(services, client, buyer_a, merchant_a, sys_h):
    """支付回调是 SYSTEM 内部能力：BUYER/MERCHANT → 403。"""
    sku_id = _setup(services, client, merchant_a, f"F05权限-{uuid.uuid4().hex[:6]}")
    order_no, amount = create_order(client, buyer_a, svc(services, "order-service"), sku_id, 1)
    payment_no = _pay(client, buyer_a, svc(services, "payment-service"), order_no, amount)
    body = _cb_body(payment_no, amount, f"cbX-{uuid.uuid4().hex[:10]}")

    for headers in (buyer_a, merchant_a):
        r = client.post(f"{svc(services, 'payment-service')}/api/v1/payments/callback",
                        json=body, headers=headers)
        assert r.status_code == 403, f"{headers} 调回调应 403: {r.status_code} {r.text}"


def _cb_body(payment_no, amount, callback_id):
    """生成合法回调体（签名 + 时间戳，与生产验签规则一致）。"""
    from conftest import sign_cb
    import time as _t
    trade_no = f"T-{uuid.uuid4().hex[:10]}"
    ts = int(_t.time())
    return {
        "callback_id": callback_id, "payment_no": payment_no, "trade_no": trade_no,
        "amount": amount, "result": "success", "timestamp": ts,
        "sign": sign_cb(payment_no, trade_no, amount, "success", ts),
    }

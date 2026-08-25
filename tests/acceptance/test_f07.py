"""F07 确认收货 —— 最终业务验收。

验收标准（需求文档 10.1）：待签收订单确认后变为已完成。
角色：BUYER。
必须验证：SHIPPED → COMPLETED；BUYER_A 只能确认自己的订单
（BUYER_B 不能确认 BUYER_A 的订单）；MERCHANT 不能代替买家确认收货。
"""
import uuid

from conftest import (create_order, db, new_sku, pay_and_callback, q, ship_order,
                      svc, wait_order_status)

PRICE = 55.00


def _shipped_order(services, client, buyer_a, sys_h, merchant_h, sku_id):
    """下单→支付→发货至 SHIPPED。"""
    order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                    sku_id, 1)
    pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                     order_no, amount)
    # 支付推进为事件异步（PaymentSucceeded → order consumer）：发货前必须等待
    # PENDING_PAYMENT → PENDING_SHIPMENT，否则会 409「当前状态不可发货」
    wait_order_status(db(), order_no, "PENDING_SHIPMENT")
    ship_order(client, merchant_h, svc(services, "order-service"), order_no,
               tracking_no=f"SF-F07-{uuid.uuid4().hex[:8]}")
    return order_no


def test_f07_confirm_receipt(services, client, buyer_a, merchant_a, sys_h):
    """确认收货：SHIPPED → COMPLETED，完成时间落账。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F07收货-{uuid.uuid4().hex[:6]}", PRICE, 20, 1001)
        order_no = _shipped_order(services, client, buyer_a, sys_h, merchant_a, sku_id)
        wait_order_status(conn, order_no, "SHIPPED")

        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/confirm",
                        headers=buyer_a)
        assert r.status_code == 200, f"确认收货失败: {r.text}"

        rows = q(conn, "SELECT status, completed_at FROM order_db.orders WHERE order_no=%s",
                 (order_no,))
        assert rows[0][0] == "COMPLETED", f"状态应 COMPLETED: {rows}"
        assert rows[0][1] is not None, "应记录完成时间"
        logs = q(conn, "SELECT from_status, to_status FROM order_db.order_status_logs "
                       "WHERE order_id=(SELECT id FROM order_db.orders WHERE order_no=%s)",
                 (order_no,))
        assert logs.count(("SHIPPED", "COMPLETED")) == 1, f"迁移应恰 1 次: {logs}"

        # 重复确认：幂等
        r2 = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/confirm",
                         headers=buyer_a)
        assert r2.status_code == 200, f"重复确认应幂等: {r2.text}"
    finally:
        conn.close()


def test_f07_cannot_confirm_others_order(services, client, buyer_a, buyer_b, merchant_a,
                                         sys_h):
    """BUYER_B 不能确认 BUYER_A 的订单（数据隔离）。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F07隔离-{uuid.uuid4().hex[:6]}", PRICE, 20, 1001)
        order_no = _shipped_order(services, client, buyer_a, sys_h, merchant_a, sku_id)
        wait_order_status(conn, order_no, "SHIPPED")

        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/confirm",
                        headers=buyer_b)
        assert r.status_code in (403, 404), f"他人订单确认应拒绝: {r.status_code} {r.text}"
        assert order_status_now(conn, order_no) == "SHIPPED", "他人确认不得推进订单"
    finally:
        conn.close()


def test_f07_merchant_cannot_confirm(services, client, buyer_a, merchant_a, sys_h):
    """MERCHANT 不能代替买家确认收货（无 order:confirm_self）→ 403。"""
    sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                     svc(services, "inventory-service"),
                     f"F07商家-{uuid.uuid4().hex[:6]}", PRICE, 20, 1001)
    order_no = _shipped_order(services, client, buyer_a, sys_h, merchant_a, sku_id)
    r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/confirm",
                    headers=merchant_a)
    assert r.status_code == 403, f"MERCHANT 确认收货应 403: {r.status_code} {r.text}"


def order_status_now(conn, order_no):
    rows = q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_no,))
    return rows[0][0] if rows else None

"""F04 取消订单 —— 最终业务验收。

验收标准（需求文档 10.1）：待支付订单取消后，库存正确回补。
角色：BUYER。
必须验证：PENDING_PAYMENT → CANCELLED；库存正确回补；重复取消不重复释放；
BUYER_A 不能取消 BUYER_B 订单；已支付订单不能按待支付取消逻辑处理。
"""
import uuid

from conftest import (create_order, db, new_sku, pay_and_callback, q, stock, svc,
                      wait_order_status)

PRICE = 45.00


def _setup(services, client, merchant_a, name, stock_qty=20):
    return new_sku(client, merchant_a, svc(services, "product-service"),
                   svc(services, "inventory-service"), name, PRICE, stock_qty, 1001)


def test_f04_cancel_releases_stock(services, client, buyer_a, merchant_a):
    """取消待支付订单：状态 CANCELLED、库存正确回补、重复取消不重复释放。"""
    conn = db()
    try:
        sku_id = _setup(services, client, merchant_a, f"F04取消-{uuid.uuid4().hex[:6]}")
        order_no, _ = create_order(client, buyer_a, svc(services, "order-service"), sku_id, 3)
        before = stock(conn, sku_id)
        assert before["locked"] == 3, f"下单后应锁定 3: {before}"

        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/cancel",
                        headers=buyer_a)
        assert r.status_code == 200, f"取消失败: {r.text}"
        assert order_row_status(conn, order_no) == "CANCELLED"

        after = stock(conn, sku_id)
        assert after["available"] == before["available"] + 3, f"可售应回补 3: {after}"
        assert after["locked"] == before["locked"] - 3, f"锁定应释放 3: {after}"
        assert after["sold"] == before["sold"]

        # 重复取消：幂等返回，库存不重复回补
        r2 = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/cancel",
                         headers=buyer_a)
        assert r2.status_code == 200, f"重复取消应幂等 200: {r2.text}"
        final = stock(conn, sku_id)
        assert final == after, f"重复取消不得重复释放库存: {after} -> {final}"
        # 释放流水恰一条（幂等键）
        rel = len(q(conn, "SELECT 1 FROM inventory_db.inventory_log WHERE sku_id=%s "
                          "AND op_type='RELEASE' AND biz_no=%s", (sku_id, order_no)))
        assert rel == 1, f"释放流水应恰 1 条: {rel}"
    finally:
        conn.close()


def test_f04_cannot_cancel_others_order(services, client, buyer_a, buyer_b, merchant_a):
    """BUYER_B 不能取消 BUYER_A 的订单（数据隔离）。"""
    conn = db()
    try:
        sku_id = _setup(services, client, merchant_a, f"F04隔离-{uuid.uuid4().hex[:6]}")
        order_no, _ = create_order(client, buyer_a, svc(services, "order-service"), sku_id, 1)
        locked_before = stock(conn, sku_id)["locked"]

        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/cancel",
                        headers=buyer_b)
        assert r.status_code in (403, 404), f"他人订单取消应拒绝: {r.status_code} {r.text}"
        assert order_row_status(conn, order_no) == "PENDING_PAYMENT", "订单不应被他人取消"
        assert stock(conn, sku_id)["locked"] == locked_before, "库存不得被他人释放"
    finally:
        conn.close()


def test_f04_paid_order_not_cancelled_by_pending_logic(services, client, buyer_a, merchant_a,
                                                       sys_h):
    """已支付订单（PENDING_SHIPMENT）不能按待支付取消处理：拒绝且库存不动。"""
    conn = db()
    try:
        sku_id = _setup(services, client, merchant_a, f"F04已支付-{uuid.uuid4().hex[:6]}")
        order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                        sku_id, 2)
        pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                         order_no, amount)
        wait_order_status(conn, order_no, "PENDING_SHIPMENT")
        locked_before = stock(conn, sku_id)["locked"]

        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/cancel",
                        headers=buyer_a)
        assert r.status_code != 200, f"已支付订单不应被待支付取消逻辑取消: {r.text}"
        assert order_row_status(conn, order_no) == "PENDING_SHIPMENT", "订单状态不得被改动"
        assert stock(conn, sku_id)["locked"] == locked_before, "已支付订单库存不得被释放"
    finally:
        conn.close()


def order_row_status(conn, order_no):
    rows = q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_no,))
    return rows[0][0] if rows else None

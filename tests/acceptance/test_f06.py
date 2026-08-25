"""F06 订单发货 —— 最终业务验收。

验收标准（需求文档 10.1）：待发货订单可发货，状态变为待签收。
角色：MERCHANT。
必须验证：PENDING_SHIPMENT → SHIPPED；物流信息正确（承运商/运单号）；
发货记录正确（物流单 + 状态流转 + 库存确认扣减）；
MERCHANT_A 不能发 MERCHANT_B 的订单；BUYER 不能调用发货接口。
"""
import time
import uuid

from conftest import (create_order, db, new_sku, pay_and_callback, q, ship_order,
                      stock, svc, wait_order_status)

PRICE = 120.00


def _prepaid_order(services, client, buyer_a, sys_h, merchant_h, sku_id, qty=1):
    """下单并支付至 PENDING_SHIPMENT，返回 (order_no, amount)。"""
    order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                    sku_id, qty)
    pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                     order_no, amount)
    return order_no, amount


def test_f06_ship_success(services, client, buyer_a, merchant_a, sys_h):
    """商家发货：订单 SHIPPED、物流单正确、库存确认扣减（sold 落账）。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F06发货-{uuid.uuid4().hex[:6]}", PRICE, 50, 1001)
        order_no, amount = _prepaid_order(services, client, buyer_a, sys_h, merchant_a, sku_id)
        wait_order_status(conn, order_no, "PENDING_SHIPMENT")
        sold0 = stock(conn, sku_id)["sold"]

        tracking = f"SF-F06-{uuid.uuid4().hex[:8]}"
        ship_order(client, merchant_a, svc(services, "order-service"), order_no,
                   tracking_no=tracking)

        # 订单 SHIPPED（发货同步推进；确认扣减由事件异步落账）
        wait_order_status(conn, order_no, "SHIPPED")
        # 库存确认：sold +1、locked -1（事件消费异步，轮询）
        deadline = time.time() + 10
        while time.time() < deadline:
            st = stock(conn, sku_id)
            if st["sold"] == sold0 + 1 and st["locked"] == 0:
                break
            time.sleep(0.4)
        st = stock(conn, sku_id)
        assert st["sold"] == sold0 + 1, f"发货确认后 sold 应 +1: {st}"
        assert st["locked"] == 0, f"锁定库存应清 0: {st}"
        assert st["available"] == 50 - 1, f"可售不变（预占时已扣）: {st}"

        # 物流信息正确
        rows = q(conn, "SELECT company, tracking_no, status FROM logistics_db.logistics_shipments "
                       "WHERE order_no=%s", (order_no,))
        assert len(rows) == 1, f"物流单应恰 1 条: {rows}"
        assert rows[0][0] == "顺丰速运" and rows[0][1] == tracking, f"物流信息错误: {rows}"
        assert rows[0][2] == "SHIPPED", f"物流状态应 SHIPPED: {rows}"

        # 发货状态流转记录
        logs = q(conn, "SELECT from_status, to_status FROM order_db.order_status_logs "
                       "WHERE order_id=(SELECT id FROM order_db.orders WHERE order_no=%s)",
                 (order_no,))
        assert logs.count(("PENDING_SHIPMENT", "SHIPPED")) == 1, f"发货迁移应恰 1 次: {logs}"
    finally:
        conn.close()


def test_f06_merchant_cannot_ship_others_order(services, client, buyer_a, merchant_a,
                                               merchant_b, sys_h):
    """MERCHANT_A 不能发货 MERCHANT_B 的订单（数据隔离）。"""
    conn = db()
    try:
        # B 商家创建商品 → 买家下单（订单归 B 商家）
        sku_id = new_sku(client, merchant_b, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F06他商-{uuid.uuid4().hex[:6]}", PRICE, 10, 2001)
        order_no, amount = _prepaid_order(services, client, buyer_a, sys_h, merchant_b, sku_id)
        wait_order_status(conn, order_no, "PENDING_SHIPMENT")

        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/ship",
                        json={"carrier": "顺丰速运", "tracking_no": f"SF-X-{uuid.uuid4().hex[:8]}"},
                        headers=merchant_a)
        assert r.status_code in (403, 404), f"跨商户发货应拒绝: {r.status_code} {r.text}"
        assert order_status_now(conn, order_no) == "PENDING_SHIPMENT", "他人订单不得被发货"

        # 正确商家可发货
        ship_order(client, merchant_b, svc(services, "order-service"), order_no,
                   tracking_no=f"SF-B-{uuid.uuid4().hex[:8]}")
        wait_order_status(conn, order_no, "SHIPPED")
    finally:
        conn.close()


def test_f06_buyer_cannot_ship(services, client, buyer_a, merchant_a, sys_h):
    """BUYER 不是商家：无 order:ship → 403。"""
    sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                     svc(services, "inventory-service"),
                     f"F06买家-{uuid.uuid4().hex[:6]}", PRICE, 10, 1001)
    order_no, amount = _prepaid_order(services, client, buyer_a, sys_h, merchant_a, sku_id)
    r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/ship",
                    json={"carrier": "顺丰速运", "tracking_no": "SF-NO"},
                    headers=buyer_a)
    assert r.status_code == 403, f"BUYER 发货应 403: {r.status_code} {r.text}"


def order_status_now(conn, order_no):
    rows = q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_no,))
    return rows[0][0] if rows else None

"""F09 售后退款 —— 最终业务验收。

验收标准（需求文档 10.1）：仅退款/退货退款流程完整，库存正确回补。
角色：BUYER + MERCHANT。
必须验证：
- 仅退款（REFUND_ONLY）：申请→审核→退款执行，售后状态/退款记录/金额正确，
  重复退款不重复处理（payment_refunds.after_sale_no 唯一），订单 REFUNDING → CLOSED；
- 退货退款（RETURN_REFUND）：申请→审核→买家填退货物流→商家确认收货→退款执行，
  状态流转正确，库存正确回补（sold→available）且不重复回补；
- 权限：BUYER_A 不能操作 BUYER_B 售后；MERCHANT_A 不能审核 MERCHANT_B 售后；
  BUYER 不能审核售后。
"""
import uuid

from conftest import (count, create_order, db, new_sku, pay_and_callback, q,
                      ship_order, stock, svc, wait_order_status, wait_until)

PRICE = 200.00


def _refund_only_flow(services, client, buyer_a, merchant_a, sys_h, sku_id, reason="不想要了"):
    """仅退款全流程：下单→支付→申请→审核→退款。返回 (order_no, after_sale_no, amount)。"""
    order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                    sku_id, 1)
    pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                     order_no, amount)
    wait_order_status(db(), order_no, "PENDING_SHIPMENT")  # 仅退款要求待发货

    r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales",
                    json={"order_no": order_no, "type": "REFUND_ONLY", "reason": reason},
                    headers=buyer_a)
    assert r.status_code == 200, f"申请仅退款失败: {r.text}"
    after_sale_no = r.json()["data"]["after_sale_no"]
    r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                    f"{after_sale_no}/review", json={"approve": True}, headers=merchant_a)
    assert r.status_code == 200, f"审核失败: {r.text}"
    return order_no, after_sale_no, amount


def test_f09_refund_only_full_flow(services, client, buyer_a, merchant_a, sys_h):
    """仅退款：审核通过即退款；订单 REFUNDING→CLOSED；退款金额正确且不重复。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F09仅退-{uuid.uuid4().hex[:6]}", PRICE, 30, 1001)
        order_no, after_sale_no, amount = _refund_only_flow(
            services, client, buyer_a, merchant_a, sys_h, sku_id)
        assert float(amount) == PRICE

        # 售后状态 → 退款执行（审核通过即触发；事件异步推进订单关闭）
        rows = q(conn, "SELECT status FROM after_sale_db.after_sales WHERE after_sale_no=%s",
                 (after_sale_no,))
        assert rows[0][0] in ("REFUNDING", "COMPLETED"), f"售后应进入退款: {rows}"
        wait_order_status(conn, order_no, "CLOSED")  # RefundCompleted → 订单 CLOSED

        # 退款记录：恰 1 条、金额正确、状态 SUCCESS
        refunds = q(conn, "SELECT after_sale_no, amount, status FROM payment_db.payment_refunds "
                          "WHERE after_sale_no=%s", (after_sale_no,))
        assert len(refunds) == 1, f"退款记录应恰 1 条: {refunds}"
        assert refunds[0][0] == after_sale_no and float(refunds[0][1]) == PRICE \
            and refunds[0][2] == "SUCCESS", f"退款记录错误: {refunds}"

        # 重复退款不重复处理：payment_refunds.after_sale_no 唯一（无第二条）
        assert count(conn, "SELECT COUNT(*) FROM payment_db.payment_refunds "
                           "WHERE after_sale_no=%s", (after_sale_no,)) == 1

        # 售后终态 COMPLETED
        rows = q(conn, "SELECT status FROM after_sale_db.after_sales WHERE after_sale_no=%s",
                 (after_sale_no,))
        assert rows[0][0] == "COMPLETED", f"售后应 COMPLETED: {rows}"

        # 仅退款不发货：库存回补=释放预占（locked→available），不产生 sold 变动
        st = stock(conn, sku_id)
        assert st["locked"] == 0, f"锁定应释放: {st}"
        assert st["available"] == 30, f"可售应回补完整: {st}"
        assert st["sold"] == 0, f"未发货不应有已售: {st}"
    finally:
        conn.close()


def test_f09_return_refund_full_flow(services, client, buyer_a, merchant_a, sys_h):
    """退货退款：审核→退货物流→确认收货→退款；库存 sold→available 正确回补且不重复。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F09退返-{uuid.uuid4().hex[:6]}", PRICE, 20, 1001)
        # 走完正向链路至 COMPLETED（可退货退款）
        order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                        sku_id, 2)
        pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                         order_no, amount)
        # 支付推进为事件异步：发货前等待 PENDING_PAYMENT → PENDING_SHIPMENT
        wait_order_status(conn, order_no, "PENDING_SHIPMENT")
        ship_order(client, merchant_a, svc(services, "order-service"), order_no,
                   tracking_no=f"SF-{uuid.uuid4().hex[:8]}")
        wait_order_status(conn, order_no, "SHIPPED")
        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/confirm",
                        headers=buyer_a)
        assert r.status_code == 200
        wait_order_status(conn, order_no, "COMPLETED")
        # sold 落账由 OrderShipped 事件异步消费（inventory-service）：轮询等待
        wait_until(lambda: stock(conn, sku_id)["sold"] == 2 and stock(conn, sku_id)["locked"] == 0,
                   timeout=15, msg=f"发货确认未落账 sold=2: {stock(conn, sku_id)}")
        sold_before = stock(conn, sku_id)["sold"]
        assert sold_before == 2, f"确认后应 sold=2: {sold_before}"

        # 申请退货退款（整单 2 件）
        r = client.get(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}",
                       headers=buyer_a)
        item_no = r.json()["data"]["items"][0]["item_no"]
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales",
                        json={"order_no": order_no, "type": "RETURN_REFUND",
                              "reason": "质量问题", "items": [{"order_item_no": item_no,
                                                               "quantity": 2}]},
                        headers=buyer_a)
        assert r.status_code == 200, f"申请退货退款失败: {r.text}"
        after_sale_no = r.json()["data"]["after_sale_no"]

        # 商家审核 → 买家填退货物流 → 商家确认收货（触发退款）
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/review", json={"approve": True}, headers=merchant_a)
        assert r.status_code == 200
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/return-ship",
                        json={"company": "顺丰速运", "tracking_no": f"SF-R-{uuid.uuid4().hex[:8]}"},
                        headers=buyer_a)
        assert r.status_code == 200, f"填写退货物流失败: {r.text}"
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/receive", headers=merchant_a)
        assert r.status_code == 200, f"确认收货失败: {r.text}"

        # 售后终态 COMPLETED；退款记录 1 条金额正确
        rows = q(conn, "SELECT status FROM after_sale_db.after_sales WHERE after_sale_no=%s",
                 (after_sale_no,))
        assert rows[0][0] == "COMPLETED", f"售后应 COMPLETED: {rows}"
        refunds = q(conn, "SELECT amount, status FROM payment_db.payment_refunds "
                          "WHERE after_sale_no=%s", (after_sale_no,))
        assert len(refunds) == 1 and float(refunds[0][0]) == PRICE * 2 \
            and refunds[0][1] == "SUCCESS", f"退款记录错误: {refunds}"
        # 订单最终 CLOSED
        wait_order_status(conn, order_no, "CLOSED")

        # 库存回补：sold 2→0（sold→available，biz_no=after_sale_no），不重复
        st = stock(conn, sku_id)
        assert st["sold"] == 0, f"退货后 sold 应回 0: {st}"
        assert st["available"] == 20, f"可售应完整回补: {st}"
        assert st["locked"] == 0
        refund_logs = count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log "
                                  "WHERE sku_id=%s AND op_type='REFUND' AND biz_no=%s",
                            (sku_id, after_sale_no))
        assert refund_logs == 1, f"库存回补流水应恰 1 条: {refund_logs}"

        # 重复确认收货（幂等）不产生第二条退款/回补
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/receive", headers=merchant_a)
        assert r.status_code == 200
        assert count(conn, "SELECT COUNT(*) FROM payment_db.payment_refunds "
                           "WHERE after_sale_no=%s", (after_sale_no,)) == 1, \
            "重复确认不得重复退款"
        assert count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log "
                           "WHERE sku_id=%s AND op_type='REFUND' AND biz_no=%s",
                     (sku_id, after_sale_no)) == 1, "重复确认不得重复回补"
    finally:
        conn.close()


def test_f09_buyer_cannot_operate_others_after_sale(services, client, buyer_a, buyer_b,
                                                    merchant_a, sys_h):
    """BUYER_B 不能对 BUYER_A 的订单发起售后（数据隔离）。"""
    sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                     svc(services, "inventory-service"),
                     f"F09隔离-{uuid.uuid4().hex[:6]}", PRICE, 10, 1001)
    order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                    sku_id, 1)
    pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                     order_no, amount)
    r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales",
                    json={"order_no": order_no, "type": "REFUND_ONLY", "reason": "越权"},
                    headers=buyer_b)
    assert r.status_code in (403, 404), f"他人订单售后应拒绝: {r.status_code} {r.text}"


def test_f09_merchant_cannot_audit_others_after_sale(services, client, buyer_a, merchant_a,
                                                     merchant_b, sys_h):
    """MERCHANT_A 不能审核 MERCHANT_B 的售后单；BUYER 不能审核售后。"""
    conn = db()
    try:
        # B 商家商品 → A 买家下单支付 → 申请仅退款（售后归 B 商家）
        sku_id = new_sku(client, merchant_b, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F09他商-{uuid.uuid4().hex[:6]}", PRICE, 10, 2001)
        order_no, amount = create_order(client, buyer_a, svc(services, "order-service"),
                                        sku_id, 1)
        pay_and_callback(client, buyer_a, sys_h, svc(services, "payment-service"),
                         order_no, amount)
        # 等待支付事件消费推进订单状态（同文件其它用例一致的等待，避免 MQ 异步竞态）
        wait_order_status(db(), order_no, "PENDING_SHIPMENT")
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales",
                        json={"order_no": order_no, "type": "REFUND_ONLY", "reason": "测试"},
                        headers=buyer_a)
        after_sale_no = r.json()["data"]["after_sale_no"]

        # MERCHANT_A 审核 → 拒绝
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/review", json={"approve": True}, headers=merchant_a)
        assert r.status_code in (403, 404), f"跨商户审核应拒绝: {r.status_code} {r.text}"
        # BUYER 审核 → 拒绝
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/review", json={"approve": True}, headers=buyer_a)
        assert r.status_code == 403, f"BUYER 审核应 403: {r.status_code} {r.text}"
        # 正确商家可审核
        r = client.post(f"{svc(services, 'after-sale-service')}/api/v1/after-sales/"
                        f"{after_sale_no}/review", json={"approve": True}, headers=merchant_b)
        assert r.status_code == 200, f"正确商家审核应成功: {r.text}"
        wait_order_status(conn, order_no, "CLOSED")
    finally:
        conn.close()

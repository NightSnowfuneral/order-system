"""F01 创建订单 —— 最终业务验收。

验收标准（需求文档 10.1）：商品存在且库存充足时，订单创建成功，库存扣减正确。
角色：BUYER。
必须验证：buyer_id / merchant_id / SKU / 购买数量 / 订单金额 / 库存变化 /
初始状态 PENDING_PAYMENT / 买家越权（不得伪造他人 buyer_id）。
"""
import uuid
from conftest import (count, create_order, db, new_sku, order_row, q, stock, svc)

QTY = 2
PRICE = 88.50


def _assert_order_domain(conn, order_no, buyer_uid, merchant_id, sku_id, qty, price):
    """数据库层验证订单归属/明细/金额/状态。"""
    row = order_row(conn, order_no)
    assert row is not None, "订单不存在"
    _, uid, mid, status, total, freight, _ = row
    assert uid == buyer_uid, f"buyer_id 应为 {buyer_uid}: {uid}"
    assert mid == merchant_id, f"merchant_id 应为 {merchant_id}: {mid}"
    assert status == "PENDING_PAYMENT", f"初始状态应 PENDING_PAYMENT: {status}"

    items = q(conn, "SELECT sku_id, quantity, sku_price, subtotal FROM order_db.order_items "
                    "WHERE order_id=(SELECT id FROM order_db.orders WHERE order_no=%s)", (order_no,))
    assert len(items) == 1, f"明细应恰 1 条: {items}"
    i_sku, i_qty, i_price, i_sub = items[0]
    assert i_sku == sku_id, f"SKU 应 {sku_id}: {i_sku}"
    assert i_qty == qty, f"数量应 {qty}: {i_qty}"
    assert float(i_price) == price, f"单价应 {price}: {i_price}"
    assert float(i_sub) == price * qty, f"小计应 {price*qty}: {i_sub}"
    assert float(total) == float(freight) + price * qty, \
        f"总额应=运费+明细小计: total={total} freight={freight}"


def test_f01_create_order_success(services, client, buyer_a, merchant_a):
    """完整主流程：创建商品→设置库存→买家下单→验证订单与库存。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F01耳机-{uuid.uuid4().hex[:6]}", PRICE, 100, 1001)
        before = stock(conn, sku_id)
        assert before["available"] == 100, f"库存设置失败: {before}"

        order_no, total = create_order(client, buyer_a, svc(services, "order-service"),
                                       sku_id, QTY)
        assert total is not None and float(total) > 0, "订单金额应存在"

        _assert_order_domain(conn, order_no, buyer_uid=1, merchant_id=1001,
                             sku_id=sku_id, qty=QTY, price=PRICE)
        after = stock(conn, sku_id)
        assert after["available"] == before["available"] - QTY, \
            f"可售库存应扣减 {QTY}: {before} -> {after}"
        assert after["locked"] == before["locked"] + QTY, \
            f"锁定库存应增加 {QTY}: {before} -> {after}"
        assert after["sold"] == before["sold"], f"已售库存不应变化: {before} -> {after}"
        # 库存流水：预占操作应留有记录
        logs = count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log WHERE sku_id=%s "
                           "AND op_type='OCCUPY'", (sku_id,))
        assert logs >= 1, "预占应写库存流水"
    finally:
        conn.close()


def test_f01_buyer_cannot_spoof_buyer_id(services, client, buyer_a, merchant_a):
    """买家不得通过请求体传入 buyer_id 越权创建他人订单：字段被忽略，归属仍为 token 用户。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F01越权-{uuid.uuid4().hex[:6]}", PRICE, 50, 1001)
        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders", json={
            "client_request_id": f"SPOOF-{uuid.uuid4().hex[:10]}",
            "items": [{"sku_id": sku_id, "quantity": 1}],
            "receiver_name": "张三", "receiver_phone": "13800138000",
            "receiver_address": "上海市浦东新区",
            "buyer_id": 999, "user_id": 999,  # 尝试伪造归属（schema 无此字段 → 忽略）
        }, headers=buyer_a)
        assert r.status_code == 200, f"下单失败: {r.text}"
        order_no = r.json()["data"]["order_no"]
        _assert_order_domain(conn, order_no, buyer_uid=1, merchant_id=1001,
                             sku_id=sku_id, qty=1, price=PRICE)
    finally:
        conn.close()


def test_f01_merchant_cannot_create_order(services, client, merchant_a):
    """商家不是买家：MERCHANT 无 order:create → 403。"""
    r = client.post(f"{svc(services, 'order-service')}/api/v1/orders", json={
        "client_request_id": f"X-{uuid.uuid4().hex[:10]}",
        "items": [{"sku_id": 1, "quantity": 1}],
        "receiver_name": "张三", "receiver_phone": "13800138000",
        "receiver_address": "上海市浦东新区",
    }, headers=merchant_a)
    assert r.status_code == 403, f"MERCHANT 下单应 403: {r.status_code} {r.text}"

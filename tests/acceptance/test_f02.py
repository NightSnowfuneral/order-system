"""F02 库存不足 —— 最终业务验收。

验收标准（需求文档 10.1）：库存不足时，下单失败并返回明确错误，库存不变。
角色：BUYER。
必须验证：订单创建失败（明确错误 40910）／库存不能变负、无错误扣减／
不产生错误订单／无部分扣库存／失败订单不导致库存永久锁定。
"""
import uuid

from conftest import (count, db, new_sku, q, stock, svc)

STOCK = 5
BUY = 10


def test_f02_insufficient_stock_rejected(services, client, buyer_a, merchant_a):
    """库存 5 买 10：下单失败、库存分毫不动、无订单产生。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F02不足-{uuid.uuid4().hex[:6]}", 66.00, STOCK, 1001)
        before = stock(conn, sku_id)
        assert before["available"] == STOCK and before["locked"] == 0

        client_rid = f"F02-{uuid.uuid4().hex[:10]}"
        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders", json={
            "client_request_id": client_rid,
            "items": [{"sku_id": sku_id, "quantity": BUY}],
            "receiver_name": "张三", "receiver_phone": "13800138000",
            "receiver_address": "上海市浦东新区",
        }, headers=buyer_a)
        assert r.status_code != 200, f"库存不足不应下单成功: {r.text}"
        body = r.json()
        assert body["code"] == 40910, f"应返回明确错误码 40910(库存不足): {body}"

        # 库存分毫不动（不能变负、不能部分扣减、不能锁定）
        after = stock(conn, sku_id)
        assert after == before, f"库存必须保持不变: before={before} after={after}"
        assert after["available"] >= 0 and after["locked"] == 0, f"库存状态错误: {after}"

        # 不产生错误订单
        n = count(conn, "SELECT COUNT(*) FROM order_db.orders WHERE client_request_id=%s",
                  (client_rid,))
        assert n == 0, "失败下单不应落订单记录"
        # 无预占流水（未产生任何库存变动）
        logs = count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log WHERE sku_id=%s",
                     (sku_id,))
        assert logs == 1, f"仅初始 adjust 一条流水，不应有预占/回补: {logs}"
    finally:
        conn.close()


def test_f02_exact_stock_succeeds_then_more_fails(services, client, buyer_a, merchant_a):
    """边界：库存恰好等于购买量 → 成功；再次超量购买 → 失败且库存不变（不永久锁定）。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F02边界-{uuid.uuid4().hex[:6]}", 33.00, STOCK, 1001)
        # 恰好买完
        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders", json={
            "client_request_id": f"F02B-{uuid.uuid4().hex[:10]}",
            "items": [{"sku_id": sku_id, "quantity": STOCK}],
            "receiver_name": "张三", "receiver_phone": "13800138000",
            "receiver_address": "上海市浦东新区",
        }, headers=buyer_a)
        assert r.status_code == 200, f"恰好买完应成功: {r.text}"
        after_buy_all = stock(conn, sku_id)
        assert after_buy_all["available"] == 0 and after_buy_all["locked"] == STOCK

        # 再买 1 → 失败，库存不变（不产生负库存、不永久锁定）
        r2 = client.post(f"{svc(services, 'order-service')}/api/v1/orders", json={
            "client_request_id": f"F02C-{uuid.uuid4().hex[:10]}",
            "items": [{"sku_id": sku_id, "quantity": 1}],
            "receiver_name": "张三", "receiver_phone": "13800138000",
            "receiver_address": "上海市浦东新区",
        }, headers=buyer_a)
        assert r2.status_code != 200 and r2.json()["code"] == 40910, f"应 40910: {r2.text}"
        final = stock(conn, sku_id)
        assert final == after_buy_all, f"失败下单不得改变库存: {final}"
    finally:
        conn.close()

"""F10 订单查询 —— 最终业务验收。

验收标准（需求文档 10.1）：订单列表和详情查询正确，支持分页和状态筛选。
角色：BUYER + MERCHANT。
必须验证：分页（page/page_size/total/items）、状态筛选、订单详情（含明细/状态流转）、
数据归属（BUYER_A 看不到 BUYER_B 订单；MERCHANT_A 看不到 MERCHANT_B 订单）。
"""
import uuid

from conftest import (create_order, db, new_sku, pay_and_callback, q, svc,
                      wait_order_status)

PRICE = 66.00


def _new_order(services, client, buyer_h, merchant_h, sys_h, name, qty=1, pay=False,
               cancel=False):
    """创建一个独立 SKU 的订单。pay=True 支付至 PENDING_SHIPMENT；
    cancel=True 取消为 CANCELLED；默认保持 PENDING_PAYMENT。返回 order_no。"""
    sku_id = new_sku(client, merchant_h, svc(services, "product-service"),
                     svc(services, "inventory-service"), name, PRICE, 30, 1001)
    order_no, _ = create_order(client, buyer_h, svc(services, "order-service"), sku_id, qty)
    if cancel:
        r = client.post(f"{svc(services, 'order-service')}/api/v1/orders/{order_no}/cancel",
                        headers=buyer_h)
        assert r.status_code == 200
    elif pay:
        pay_and_callback(client, buyer_h, sys_h, svc(services, "payment-service"),
                         order_no, PRICE * qty)
    return order_no


def test_f10_buyer_list_paging_filter_detail(services, client, buyer_a, buyer_b, merchant_a,
                                             sys_h):
    """买家视角：分页 / 状态筛选 / 详情（明细+状态流转）全部正确。"""
    conn = db()
    try:
        order_url = svc(services, "order-service")
        total0 = q(conn, "SELECT COUNT(*) FROM order_db.orders WHERE user_id=1")[0][0]
        # 三种状态的订单各一个：待付款（默认）、已取消、待发货（支付）
        o_pay = _new_order(services, client, buyer_a, merchant_a, sys_h, f"F10待付-{uuid.uuid4().hex[:6]}")
        o_can = _new_order(services, client, buyer_a, merchant_a, sys_h,
                           f"F10取消-{uuid.uuid4().hex[:6]}", cancel=True)
        o_ship = _new_order(services, client, buyer_a, merchant_a, sys_h,
                            f"F10待发-{uuid.uuid4().hex[:6]}", pay=True)
        # 支付推进为事件异步：筛选断言前必须确认 o_ship 已至 PENDING_SHIPMENT
        wait_order_status(conn, o_ship, "PENDING_SHIPMENT")

        # 列表（无筛选）：total 增加 3，含全部新订单
        r = client.get(f"{order_url}/api/v1/orders?page=1&page_size=20", headers=buyer_a)
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["total"] == total0 + 3, f"total 应 +3: {data['total']}"
        assert data["page"] == 1 and data["page_size"] == 20
        all_no = {item["order_no"] for item in data["items"]}
        assert {o_pay, o_can, o_ship} <= all_no, f"应包含新订单: {all_no}"

        # 状态筛选
        for status, expect in (("PENDING_PAYMENT", o_pay), ("CANCELLED", o_can),
                               ("PENDING_SHIPMENT", o_ship)):
            r = client.get(f"{order_url}/api/v1/orders?status={status}", headers=buyer_a)
            items = r.json()["data"]["items"]
            nos = {it["order_no"] for it in items}
            assert expect in nos, f"筛选 {status} 应含 {expect}: {nos}"
            assert all(it["status"] == status for it in items), f"筛选 {status} 结果状态错误"

        # 分页：page_size=2，页码正确、每页条数=page_size（数据总量随历史增长，
        # 用相对断言：total=total0+3；两页数据互不重叠）
        r1 = client.get(f"{order_url}/api/v1/orders?page=1&page_size=2", headers=buyer_a)
        d1 = r1.json()["data"]
        assert d1["total"] == total0 + 3 and len(d1["items"]) == 2 and d1["page"] == 1
        r2 = client.get(f"{order_url}/api/v1/orders?page=2&page_size=2", headers=buyer_a)
        d2 = r2.json()["data"]
        assert d2["total"] == total0 + 3 and len(d2["items"]) == 2 and d2["page"] == 2
        ids1 = {it["order_no"] for it in d1["items"]}
        ids2 = {it["order_no"] for it in d2["items"]}
        assert ids1.isdisjoint(ids2), "分页结果不得重叠/重复"

        # 详情：含明细与状态流转记录，归属正确
        r = client.get(f"{order_url}/api/v1/orders/{o_pay}", headers=buyer_a)
        assert r.status_code == 200
        det = r.json()["data"]
        # 详情响应契约不含 user_id（归属由服务端 token 强制，隔离由他人查询 403/404 验证）
        assert det["order_no"] == o_pay and det["status"] == "PENDING_PAYMENT" \
            and det["merchant_id"] == 1001
        assert len(det["items"]) == 1 and det["items"][0]["sku_id"] > 0, "详情应含明细"
        assert "status_logs" in det and len(det["status_logs"]) >= 1, "详情应含状态流转"
    finally:
        conn.close()


def test_f10_data_isolation(services, client, buyer_a, buyer_b, merchant_a, merchant_b,
                            sys_h):
    """数据隔离：BUYER 只见自己订单、MERCHANT 只见本商户订单、跨身份详情不可见。"""
    order_url = svc(services, "order-service")
    # A 买家 + A 商家 一个订单
    o_a = _new_order(services, client, buyer_a, merchant_a, sys_h, f"F10隔离-{uuid.uuid4().hex[:6]}")
    # B 商家商品 + A 买家 一个订单（归 B 商家）
    sku_b = new_sku(client, merchant_b, svc(services, "product-service"),
                    svc(services, "inventory-service"), f"F10B商-{uuid.uuid4().hex[:6]}",
                    PRICE, 10, 2001)
    o_b = create_order(client, buyer_a, order_url, sku_b, 1)[0]

    # BUYER_B 列表不含 BUYER_A 的订单；详情不可见
    r = client.get(f"{order_url}/api/v1/orders", headers=buyer_b)
    nos = {it["order_no"] for it in r.json()["data"]["items"]}
    assert o_a not in nos and o_b not in nos, f"BUYER_B 不应看到他人订单: {nos}"
    for order_no in (o_a, o_b):
        r = client.get(f"{order_url}/api/v1/orders/{order_no}", headers=buyer_b)
        assert r.status_code in (403, 404), f"BUYER_B 查看他人订单应拒绝: {order_no}"

    # MERCHANT_A 列表：含自己的订单，不含 B 商家的订单；B 订单详情不可见
    r = client.get(f"{order_url}/api/v1/orders", headers=merchant_a)
    nos = {it["order_no"] for it in r.json()["data"]["items"]}
    assert o_a in nos, f"MERCHANT_A 应看到本商户订单: {nos}"
    assert o_b not in nos, f"MERCHANT_A 不应看到 B 商户订单: {nos}"
    r = client.get(f"{order_url}/api/v1/orders/{o_b}", headers=merchant_a)
    assert r.status_code in (403, 404), f"MERCHANT_A 查看他商户订单应拒绝: {r.status_code}"

    # MERCHANT_B 列表：含自己的订单，不含 A 的订单；A 订单详情不可见
    r = client.get(f"{order_url}/api/v1/orders", headers=merchant_b)
    nos = {it["order_no"] for it in r.json()["data"]["items"]}
    assert o_b in nos and o_a not in nos, f"MERCHANT_B 列表归属错误: {nos}"
    r = client.get(f"{order_url}/api/v1/orders/{o_a}", headers=merchant_b)
    assert r.status_code in (403, 404), f"MERCHANT_B 查看 A 订单应拒绝: {r.status_code}"

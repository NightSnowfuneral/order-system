"""订单 API 集成测试（真实 MySQL：order_db + 假下游客户端）。

覆盖验收项 1-8：创建订单 / 列表 / 详情 / 取消 / 状态流转 / 流转日志 / 发货 / 确认收货；
重点验收 F01（创建订单）、F04（取消库存回补）、F10（订单查询），
外加：幂等（client_request_id / 重复取消 / 重复发货 / 重复确认）、
异常（SKU 不存在 / 不可购买 / 库存不足补偿 / 下游不可用）、
AUTH（BUYER/MERCHANT/SYSTEM 权限矩阵与数据隔离）。
"""
import json
import uuid
from decimal import Decimal

from sqlalchemy import text


# ============================================================
# 工具
# ============================================================
def _money(v) -> Decimal:
    """响应金额是字符串（如 "198.00"），转 Decimal 比较。"""
    return Decimal(str(v))


def _db_rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


# ============================================================
# F01：创建订单（校验商品 → 预占 → 订单+明细+日志+Outbox）
# ============================================================
def test_f01_create_order_success(client, headers, buyer, order_helper, fake_client, test_db):
    """创建订单：快照/金额/状态日志/Outbox 落库，库存预占调用正确（F01）。"""
    data = order_helper["create"](items=[
        {"sku_id": order_helper["new_sku"](name="蓝牙耳机", price="99.00"), "quantity": 2},
        {"sku_id": order_helper["new_sku"](name="数据线", price="29.90"), "quantity": 1},
    ])
    assert data["status"] == "PENDING_PAYMENT"
    assert data["item_count"] == 2
    assert data["merchant_id"] == 1001   # 订单归属商户来自 SKU 业务数据
    assert _money(data["total_amount"]) == Decimal("227.90")   # 99*2 + 29.9
    assert _money(data["freight_amount"]) == Decimal("0.00")

    # 商品快照（sku_name_snapshot / sku_price_snapshot）
    names = {i["sku_name"]: i["sku_price"] for i in data["items"]}
    assert names == {"蓝牙耳机": "99.00", "数据线": "29.90"}
    assert data["items"][0]["subtotal"] == "198.00"

    # 初始状态日志（from=None → PENDING_PAYMENT）
    first_log = data["status_logs"][0]
    assert first_log["from_status"] is None and first_log["to_status"] == "PENDING_PAYMENT"
    assert first_log["operator_type"] == "USER"

    # 预占调用（order_no + 每个 SKU 一次）
    assert [(sku, data["order_no"], qty) for sku, no, qty in fake_client.calls["occupy"]] is not None
    assert len(fake_client.calls["occupy"]) == 2
    assert all(no == data["order_no"] for _, no, _ in fake_client.calls["occupy"])

    # DB：orders / order_items / order_status_logs / outbox(OrderCreated)
    order = _db_rows(test_db, "SELECT status, total_amount, merchant_id, expire_at, client_request_id "
                              "FROM orders WHERE order_no = :no", no=data["order_no"])[0]
    assert order[0] == "PENDING_PAYMENT" and order[2] == 1001
    assert _money(order[1]) == Decimal("227.90")
    assert order[4].startswith("TESTCR-")
    items = _db_rows(test_db, "SELECT COUNT(*) FROM order_items WHERE order_id = "
                              "(SELECT id FROM orders WHERE order_no = :no)", no=data["order_no"])[0][0]
    logs = _db_rows(test_db, "SELECT COUNT(*) FROM order_status_logs WHERE order_id = "
                             "(SELECT id FROM orders WHERE order_no = :no)", no=data["order_no"])[0][0]
    evt = _db_rows(test_db, "SELECT event_type, status FROM outbox_events "
                            "WHERE aggregate_id = :no", no=data["order_no"])[0]
    assert items == 2 and logs == 1
    assert evt[0] == "OrderCreated" and evt[1] == "PENDING"


def test_create_order_validation(client, headers, buyer, order_helper):
    """参数校验：空明细 / 数量为 0 / 重复 SKU → 400。"""
    sku = order_helper["new_sku"]()
    rid = f"TESTCR-{uuid.uuid4().hex[:12]}"
    # 空明细
    r = client.post("/api/v1/orders", json={
        "client_request_id": rid, "items": [],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 400
    # 数量 0
    r = client.post("/api/v1/orders", json={
        "client_request_id": rid, "items": [{"sku_id": sku, "quantity": 0}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 400
    # 同一订单内 SKU 重复
    r = client.post("/api/v1/orders", json={
        "client_request_id": rid,
        "items": [{"sku_id": sku, "quantity": 1}, {"sku_id": sku, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 400
    assert r.json()["code"] == 40000


def test_create_order_sku_not_found(client, headers, buyer, fake_client):
    """SKU 不存在（product 404）→ 404；不触发预占。"""
    r = client.post("/api/v1/orders", json={
        "client_request_id": f"TESTCR-{uuid.uuid4().hex[:12]}",
        "items": [{"sku_id": 999999999, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 404 and r.json()["code"] == 40400
    assert fake_client.calls["occupy"] == []


def test_create_order_sku_off_sale(client, headers, buyer, order_helper, fake_client):
    """SKU 已下架 → 409（商品不可购买）；不触发预占。"""
    sku = order_helper["new_sku"](sku_status="OFF_SALE", spu_status="ON_SALE")
    r = client.post("/api/v1/orders", json={
        "client_request_id": f"TESTCR-{uuid.uuid4().hex[:12]}",
        "items": [{"sku_id": sku, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 409 and r.json()["code"] == 40900
    assert fake_client.calls["occupy"] == []


def test_create_order_mixed_merchant_rejected(client, headers, buyer, order_helper):
    """订单内商品分属不同商家 → 400（订单 merchant_id 单一）。"""
    sku1 = order_helper["new_sku"](merchant_id=1001)
    sku2 = order_helper["new_sku"](merchant_id=1002)
    r = client.post("/api/v1/orders", json={
        "client_request_id": f"TESTCR-{uuid.uuid4().hex[:12]}",
        "items": [{"sku_id": sku1, "quantity": 1}, {"sku_id": sku2, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 400


# ============================================================
# 库存不足（F02 语义）+ 创建失败库存释放补偿
# ============================================================
def test_create_order_insufficient_stock_releases_previous(
        client, headers, buyer, order_helper, fake_client, test_db):
    """第二个 SKU 库存不足 → 40910；已预占的第一个 SKU 被补偿释放（创建失败必须回补）。"""
    sku1 = order_helper["new_sku"]()
    sku2 = order_helper["new_sku"]()
    fake_client.stock_short_skus.add(sku2)
    rid = f"TESTCR-{uuid.uuid4().hex[:12]}"

    r = client.post("/api/v1/orders", json={
        "client_request_id": rid,
        "items": [{"sku_id": sku1, "quantity": 1}, {"sku_id": sku2, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(buyer))
    assert r.status_code == 409 and r.json()["code"] == 40910

    # 补偿：sku1 被释放（幂等），sku2 从未预占不释放
    assert len(fake_client.calls["release"]) == 1
    assert fake_client.calls["release"][0][0] == sku1
    # 该幂等键无任何订单落库
    rows = _db_rows(test_db, "SELECT COUNT(*) FROM orders WHERE client_request_id = :rid",
                    rid=rid)[0][0]
    assert rows == 0


def test_create_order_downstream_unavailable(client, headers, buyer, order_helper, fake_client):
    """inventory 不可用 → 503（50301）；无订单落库。"""
    sku = order_helper["new_sku"]()
    fake_client.downstream_down = True
    try:
        r = client.post("/api/v1/orders", json={
            "client_request_id": f"TESTCR-{uuid.uuid4().hex[:12]}",
            "items": [{"sku_id": sku, "quantity": 1}],
            "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
            headers=headers(buyer))
        assert r.status_code == 503 and r.json()["code"] == 50301
    finally:
        fake_client.downstream_down = False


# ============================================================
# 幂等：client_request_id 重复创建
# ============================================================
def test_create_idempotent_by_client_request_id(
        client, headers, buyer, order_helper, fake_client, test_db):
    """同一 client_request_id 重复下单：返回原订单，不重复预占/创建。"""
    sku = order_helper["new_sku"]()
    rid = f"TESTCR-{uuid.uuid4().hex[:16]}"
    body = {
        "client_request_id": rid,
        "items": [{"sku_id": sku, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a",
    }
    r1 = client.post("/api/v1/orders", json=body, headers=headers(buyer))
    assert r1.status_code == 200
    r2 = client.post("/api/v1/orders", json=body, headers=headers(buyer))
    assert r2.status_code == 200
    assert r1.json()["data"]["order_no"] == r2.json()["data"]["order_no"]
    # 只预占一次、无释放补偿、DB 仅一行
    assert len(fake_client.calls["occupy"]) == 1
    assert fake_client.calls["release"] == []
    rows = _db_rows(test_db, "SELECT COUNT(*) FROM orders WHERE client_request_id = :rid",
                    rid=rid)[0][0]
    assert rows == 1


# ============================================================
# F04：取消订单 → 库存回补
# ============================================================
def test_f04_cancel_releases_stock(client, headers, buyer, order_helper, fake_client, test_db):
    """取消待支付订单：状态流转 + cancelled_at + 库存回补（F04）。"""
    data = order_helper["create"](items=[
        {"sku_id": order_helper["new_sku"](), "quantity": 2},
        {"sku_id": order_helper["new_sku"](), "quantity": 1},
    ])
    r = client.post(f"/api/v1/orders/{data['order_no']}/cancel", headers=headers(buyer))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "CANCELLED"

    # 库存回补：每个明细幂等释放一次
    assert len(fake_client.calls["release"]) == 2
    assert all(no == data["order_no"] for _, no, _ in fake_client.calls["release"])

    # DB：状态 + cancelled_at + 流转日志（PENDING_PAYMENT → CANCELLED）
    row = _db_rows(test_db, "SELECT status, cancelled_at FROM orders WHERE order_no = :no",
                   no=data["order_no"])[0]
    assert row[0] == "CANCELLED" and row[1] is not None
    log = _db_rows(test_db, "SELECT from_status, to_status, operator_type FROM order_status_logs "
                            "WHERE order_id = (SELECT id FROM orders WHERE order_no = :no) "
                            "ORDER BY id DESC LIMIT 1", no=data["order_no"])[0]
    assert log[0] == "PENDING_PAYMENT" and log[1] == "CANCELLED"


def test_cancel_idempotent(client, headers, buyer, order_helper, fake_client):
    """重复取消：第二次幂等成功（不重复写状态日志）；每次取消都尝试回补，
    inventory release 幂等（order_no+sku_id）保证库存只回补一次。"""
    data = order_helper["create"]()
    for _ in range(2):
        r = client.post(f"/api/v1/orders/{data['order_no']}/cancel", headers=headers(buyer))
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "CANCELLED"
    # 每次取消都发起幂等回补（补偿重试语义安全）
    assert len(fake_client.calls["release"]) == 2
    assert len({(sku, no) for sku, no, _ in fake_client.calls["release"]}) == 1


def test_cancel_not_own_order(client, headers, buyer, buyer2, order_helper):
    """买家 2 取消买家 1 的订单 → 403（只能取消自己的）。"""
    data = order_helper["create"]()
    r = client.post(f"/api/v1/orders/{data['order_no']}/cancel", headers=headers(buyer2))
    assert r.status_code == 403 and r.json()["code"] == 40300


def test_cancel_only_pending_payment(client, headers, buyer, order_helper):
    """非待支付订单不可取消 → 409。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")  # 模拟已支付
    r = client.post(f"/api/v1/orders/{data['order_no']}/cancel", headers=headers(buyer))
    assert r.status_code == 409 and r.json()["code"] == 40900


# ============================================================
# 发货（MERCHANT）
# ============================================================
SHIP_BODY = {"carrier": "顺丰速运", "tracking_no": "SF1234567890"}


def test_ship_success_writes_outbox(client, headers, buyer, merchant1, order_helper, test_db):
    """商家发货（需求 5.5）：PENDING_SHIPMENT → SHIPPED（记 shipped_at）
    + 创建物流单 + OrderShipped Outbox（含物流信息）。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                    headers=headers(merchant1))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "SHIPPED"

    row = _db_rows(test_db, "SELECT status, shipped_at FROM orders WHERE order_no = :no",
                   no=data["order_no"])[0]
    assert row[0] == "SHIPPED"
    assert row[1] is not None  # 需求：发货后记录发货时间

    evt = _db_rows(test_db, "SELECT payload FROM outbox_events WHERE aggregate_id = :no "
                            "AND event_type = 'OrderShipped'", no=data["order_no"])
    assert len(evt) == 1
    payload = json.loads(evt[0][0]) if isinstance(evt[0][0], str) else evt[0][0]
    assert payload["carrier"] == "顺丰速运"       # 物流公司
    assert payload["tracking_no"] == "SF1234567890"  # 物流单号
    assert payload["shipped_at"]                 # 发货时间
    assert payload["items"][0]["sku_id"] > 0


def test_ship_merchant_scope(client, headers, buyer, merchant2, order_helper):
    """商家 2 不能发货商家 1 的订单 → 403。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                    headers=headers(merchant2))
    assert r.status_code == 403 and r.json()["code"] == 40300


def test_ship_only_pending_shipment(client, headers, merchant1, order_helper):
    """待支付订单不可发货 → 409。"""
    data = order_helper["create"]()
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                    headers=headers(merchant1))
    assert r.status_code == 409 and r.json()["code"] == 40900


def test_ship_idempotent(client, headers, merchant1, order_helper, test_db, fake_client):
    """重复发货：第二次幂等成功，不重复写状态日志/Outbox/物流单。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    for _ in range(2):
        r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                        headers=headers(merchant1))
        assert r.status_code == 200
    logs = _db_rows(test_db, "SELECT COUNT(*) FROM order_status_logs WHERE order_id = "
                             "(SELECT id FROM orders WHERE order_no = :no) AND to_status = 'SHIPPED'",
                    no=data["order_no"])[0][0]
    evts = _db_rows(test_db, "SELECT COUNT(*) FROM outbox_events WHERE aggregate_id = :no "
                             "AND event_type = 'OrderShipped'", no=data["order_no"])[0][0]
    creates = [c for c in fake_client.calls["create_shipment"] if c[0] == data["order_no"]]
    assert logs == 1 and evts == 1
    assert len(creates) == 1  # 幂等发货不重复调物流


def test_ship_creates_shipment(client, headers, merchant1, order_helper, fake_client):
    """发货前置：以 SYSTEM 身份调 logistics 创建物流单（商家/物流公司/单号正确）。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                    headers=headers(merchant1))
    assert r.status_code == 200
    calls = fake_client.calls["create_shipment"]
    assert len(calls) == 1
    order_no, carrier, tracking_no, merchant_id = calls[0]
    assert order_no == data["order_no"]
    assert carrier == "顺丰速运" and tracking_no == "SF1234567890"
    assert merchant_id == 1001  # 商家 1


def test_ship_logistics_down_not_shipped(client, headers, merchant1, order_helper,
                                         fake_client, test_db):
    """物流服务不可用：发货失败 503，订单状态不变（可重试）。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    fake_client.shipments_down = True
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                    headers=headers(merchant1))
    assert r.status_code == 503
    row = _db_rows(test_db, "SELECT status FROM orders WHERE order_no = :no",
                   no=data["order_no"])[0]
    assert row[0] == "PENDING_SHIPMENT"  # 不推进状态，可重试
    evts = _db_rows(test_db, "SELECT COUNT(*) FROM outbox_events WHERE aggregate_id = :no "
                             "AND event_type = 'OrderShipped'", no=data["order_no"])[0][0]
    assert evts == 0


def test_ship_validation_body_required(client, headers, merchant1, order_helper):
    """发货必须填写物流公司与物流单号（schema 校验）。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    for bad in ({}, {"carrier": "顺丰"}, {"tracking_no": "SF1"}):
        r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=bad,
                        headers=headers(merchant1))
        assert r.status_code == 400


# ============================================================
# 确认收货（BUYER）
# ============================================================
def test_confirm_success(client, headers, buyer, order_helper, test_db):
    """确认收货：SHIPPED → COMPLETED + completed_at。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "SHIPPED")
    r = client.post(f"/api/v1/orders/{data['order_no']}/confirm", headers=headers(buyer))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "COMPLETED"

    row = _db_rows(test_db, "SELECT status, completed_at FROM orders WHERE order_no = :no",
                   no=data["order_no"])[0]
    assert row[0] == "COMPLETED" and row[1] is not None


def test_confirm_not_own_order(client, headers, buyer2, order_helper):
    """买家 2 确认买家 1 的订单 → 403。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "SHIPPED")
    r = client.post(f"/api/v1/orders/{data['order_no']}/confirm", headers=headers(buyer2))
    assert r.status_code == 403


def test_confirm_only_shipped(client, headers, buyer, order_helper):
    """待发货订单不可确认 → 409。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    r = client.post(f"/api/v1/orders/{data['order_no']}/confirm", headers=headers(buyer))
    assert r.status_code == 409


def test_confirm_idempotent(client, headers, buyer, order_helper, test_db):
    """重复确认：第二次幂等成功，状态日志仅一条 SHIPPED → COMPLETED。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "SHIPPED")
    for _ in range(2):
        r = client.post(f"/api/v1/orders/{data['order_no']}/confirm", headers=headers(buyer))
        assert r.status_code == 200
    logs = _db_rows(test_db, "SELECT COUNT(*) FROM order_status_logs WHERE order_id = "
                             "(SELECT id FROM orders WHERE order_no = :no) AND to_status = 'COMPLETED'",
                    no=data["order_no"])[0][0]
    assert logs == 1


# ============================================================
# F10：订单查询（列表/详情 + 数据隔离）
# ============================================================
def test_f10_list_and_detail(client, headers, buyer, buyer2, merchant1, merchant2, order_helper):
    """列表与详情：买家只见自己的；商家只见本商户的；含明细与状态日志（F10）。"""
    data = order_helper["create"](items=[
        {"sku_id": order_helper["new_sku"](name="查询SKU-A", price="59.00"), "quantity": 1},
        {"sku_id": order_helper["new_sku"](name="查询SKU-B", price="41.00"), "quantity": 1},
    ])
    order_no = data["order_no"]

    # 买家 1 列表：含自己订单（item_count 正确）
    r = client.get("/api/v1/orders", headers=headers(buyer))
    assert r.status_code == 200
    body = r.json()["data"]
    mine = [o for o in body["items"] if o["order_no"] == order_no]
    assert len(mine) == 1
    assert mine[0]["status"] == "PENDING_PAYMENT"
    assert mine[0]["item_count"] == 2
    assert _money(mine[0]["total_amount"]) == Decimal("100.00")

    # 买家 2 列表：看不到买家 1 的订单
    r2 = client.get("/api/v1/orders", headers=headers(buyer2))
    assert all(o["order_no"] != order_no for o in r2.json()["data"]["items"])

    # 商家 1 列表：含该订单；商家 2 列表：不含
    r3 = client.get("/api/v1/orders", headers=headers(merchant1))
    assert any(o["order_no"] == order_no for o in r3.json()["data"]["items"])
    r4 = client.get("/api/v1/orders", headers=headers(merchant2))
    assert all(o["order_no"] != order_no for o in r4.json()["data"]["items"])

    # 详情：明细 + 状态流转日志；买家 2 / 商家 2 越权 403
    d = client.get(f"/api/v1/orders/{order_no}", headers=headers(buyer))
    assert d.status_code == 200
    detail = d.json()["data"]
    assert [i["sku_name"] for i in detail["items"]] == ["查询SKU-A", "查询SKU-B"]
    assert detail["status_logs"][0]["to_status"] == "PENDING_PAYMENT"
    assert client.get(f"/api/v1/orders/{order_no}", headers=headers(buyer2)).status_code == 403
    assert client.get(f"/api/v1/orders/{order_no}", headers=headers(merchant2)).status_code == 403


def test_list_status_filter(client, headers, buyer, order_helper):
    """列表状态过滤：status=PENDING_PAYMENT。"""
    data = order_helper["create"]()
    r = client.get("/api/v1/orders", params={"status": "PENDING_PAYMENT"}, headers=headers(buyer))
    assert any(o["order_no"] == data["order_no"] for o in r.json()["data"]["items"])
    r = client.get("/api/v1/orders", params={"status": "CANCELLED"}, headers=headers(buyer))
    assert all(o["order_no"] != data["order_no"] for o in r.json()["data"]["items"])


def test_detail_not_found(client, headers, buyer):
    """订单不存在 → 404。"""
    r = client.get("/api/v1/orders/SO-NOT-EXIST-0001", headers=headers(buyer))
    assert r.status_code == 404 and r.json()["code"] == 40400


# ============================================================
# 需求 5.5：订单详情可见物流信息
# ============================================================
def test_detail_shipment_null_before_ship(client, headers, buyer, order_helper):
    """未发货：详情 shipment=null（订单查询可见物流信息 → 未发货无物流）。"""
    data = order_helper["create"]()
    r = client.get(f"/api/v1/orders/{data['order_no']}", headers=headers(buyer))
    assert r.status_code == 200
    assert r.json()["data"]["shipment"] is None


def test_detail_shipment_after_ship(client, headers, buyer, merchant1, order_helper,
                                    fake_client):
    """发货后：详情聚合物流信息（物流公司/单号/状态 SHIPPED）。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", json=SHIP_BODY,
                    headers=headers(merchant1))
    assert r.status_code == 200

    d = client.get(f"/api/v1/orders/{data['order_no']}", headers=headers(buyer))
    assert d.status_code == 200
    shipment = d.json()["data"]["shipment"]
    assert shipment is not None
    assert shipment["order_no"] == data["order_no"]
    assert shipment["company"] == "顺丰速运"
    assert shipment["tracking_no"] == "SF1234567890"
    assert shipment["status"] == "SHIPPED"
    # 需求 5.5：发货后记录发货时间，订单查询可见
    assert d.json()["data"]["shipped_at"] is not None
    assert len(fake_client.calls["get_shipment"]) == 1  # 详情聚合调 logistics


def test_detail_shipment_downstream_down_degrades(client, headers, buyer, order_helper,
                                                  fake_client):
    """物流服务不可用：详情降级返回（shipment=null），不阻塞订单查询。"""
    data = order_helper["create"]()
    fake_client.shipments_down = True
    r = client.get(f"/api/v1/orders/{data['order_no']}", headers=headers(buyer))
    assert r.status_code == 200
    assert r.json()["data"]["shipment"] is None


# ============================================================
# SYSTEM：超时取消 / 自动确认（内部端点）
# ============================================================
def test_timeout_cancel_success(client, headers, system, order_helper, fake_client, test_db):
    """SYSTEM 超时取消：PENDING_PAYMENT → CANCELLED + 库存回补。"""
    data = order_helper["create"]()
    r = client.post(f"/api/v1/internal/orders/{data['order_no']}/timeout-cancel",
                    headers=headers(system))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "CANCELLED"
    assert len(fake_client.calls["release"]) == 1  # 回补
    row = _db_rows(test_db, "SELECT status FROM orders WHERE order_no = :no", no=data["order_no"])[0]
    assert row[0] == "CANCELLED"


def test_timeout_cancel_conflict(client, headers, system, order_helper):
    """非待支付订单不可超时取消 → 409。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "SHIPPED")
    r = client.post(f"/api/v1/internal/orders/{data['order_no']}/timeout-cancel",
                    headers=headers(system))
    assert r.status_code == 409


def test_auto_confirm_success(client, headers, system, order_helper, test_db):
    """SYSTEM 自动确认：SHIPPED → COMPLETED。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "SHIPPED")
    r = client.post(f"/api/v1/internal/orders/{data['order_no']}/auto-confirm",
                    headers=headers(system))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "COMPLETED"
    row = _db_rows(test_db, "SELECT status FROM orders WHERE order_no = :no", no=data["order_no"])[0]
    assert row[0] == "COMPLETED"


def test_internal_endpoints_role_gate(client, headers, buyer, merchant1, order_helper):
    """内部端点不暴露：BUYER / MERCHANT → 403。"""
    data = order_helper["create"]()
    for token in (buyer, merchant1):
        r = client.post(f"/api/v1/internal/orders/{data['order_no']}/timeout-cancel",
                        headers=headers(token))
        assert r.status_code == 403 and r.json()["code"] == 40300
        r = client.post(f"/api/v1/internal/orders/{data['order_no']}/auto-confirm",
                        headers=headers(token))
        assert r.status_code == 403


# ============================================================
# AUTH：角色-权限矩阵
# ============================================================
def test_buyer_cannot_ship(client, headers, buyer, order_helper):
    """BUYER 无 order:ship → 发货 403。"""
    data = order_helper["create"]()
    r = client.post(f"/api/v1/orders/{data['order_no']}/ship", headers=headers(buyer))
    assert r.status_code == 403 and r.json()["code"] == 40300


def test_merchant_cannot_confirm_or_cancel(client, headers, merchant1, order_helper):
    """MERCHANT 无 order:confirm_self / order:cancel_self → 403。"""
    data = order_helper["create"]()
    order_helper["set_status"](data["order_no"], "SHIPPED")
    assert client.post(f"/api/v1/orders/{data['order_no']}/confirm",
                       headers=headers(merchant1)).status_code == 403
    assert client.post(f"/api/v1/orders/{data['order_no']}/cancel",
                       headers=headers(merchant1)).status_code == 403


def test_merchant_cannot_create_order(client, headers, merchant1):
    """MERCHANT 无 order:create → 创建订单 403。"""
    r = client.post("/api/v1/orders", json={
        "client_request_id": f"TESTCR-{uuid.uuid4().hex[:12]}",
        "items": [{"sku_id": 1, "quantity": 1}],
        "receiver_name": "n", "receiver_phone": "13800000000", "receiver_address": "a"},
        headers=headers(merchant1))
    assert r.status_code == 403


def test_no_token_rejected(client):
    """无 token → 401。"""
    assert client.get("/api/v1/orders").status_code == 401

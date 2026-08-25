"""库存 API 集成测试（真实 MySQL：inventory_db）。

覆盖：F01 预占 / F02 库存不足 / F03 并发防超卖 / 幂等（预占·释放·确认）×重复 /
      AUTH 权限（BUYER 全 403）/ 数据隔离（商家不能改他人库存）/ 库存流水。
测试库存行自建（sku_id 900000+），模块结束由 stock_factory 清理，不污染 seed。
"""
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text

# ============================================================
# 内部操作 helper
# ============================================================
def _occupy(client, headers, token, sku, order_no, qty=1):
    return client.post(f"/api/v1/internal/inventory/{sku}/occupy",
                       json={"order_no": order_no, "quantity": qty}, headers=headers(token))


def _release(client, headers, token, sku, order_no, qty=1):
    return client.post(f"/api/v1/internal/inventory/{sku}/release",
                       json={"order_no": order_no, "quantity": qty}, headers=headers(token))


def _confirm(client, headers, token, sku, order_no, qty=1):
    return client.post(f"/api/v1/internal/inventory/{sku}/confirm",
                       json={"order_no": order_no, "quantity": qty}, headers=headers(token))


def _stock(client, headers, token, sku):
    """商家视角查询单 SKU 库存（SYSTEM 无 inventory:view，用商家 token 查自己的库存）。"""
    r = client.get(f"/api/v1/inventory", params={"sku_id": sku}, headers=headers(token))
    assert r.status_code == 200, r.text
    return r.json()["data"]["items"][0]


# ============================================================
# F01：预占成功
# ============================================================
def test_occupy_success(client, headers, merchant1, system, stock_factory):
    """预占成功：available↓ locked↑，写 reservation + log。"""
    sku = stock_factory(900101, 1001, 10)
    r = _occupy(client, headers, system, sku, "NO-OCC-01", qty=3)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "RESERVED"
    assert data["available"] == 7 and data["locked"] == 3 and data["sold"] == 0

    inv = _stock(client, headers, merchant1, sku)
    assert (inv["available"], inv["locked"]) == (7, 3)


# ============================================================
# F02：库存不足（库存不变）
# ============================================================
def test_f02_insufficient_stock(client, headers, merchant1, system, stock_factory, test_db):
    """库存不足：409 + 40910，库存/预占/流水均不变。"""
    sku = stock_factory(900102, 1001, 1)
    r = _occupy(client, headers, system, sku, "NO-OCC-02", qty=5)
    assert r.status_code == 409
    assert r.json()["code"] == 40910

    # 库存不变（available=1, locked=0）
    inv = _stock(client, headers, merchant1, sku)
    assert (inv["available"], inv["locked"]) == (1, 0)
    # 无预占、无流水
    with test_db.engine.connect() as conn:
        res = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_reservation WHERE sku_id=:s"), {"s": sku}).scalar()
        logs = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_log WHERE sku_id=:s"), {"s": sku}).scalar()
    assert res == 0 and logs == 0


# ============================================================
# F03：并发防超卖（库存 10，100 并发各买 1）
# ============================================================
def test_f03_concurrent_no_oversell(client, headers, merchant1, system, stock_factory, test_db):
    sku = stock_factory(900103, 1001, 10)

    def _buy(i):
        return _occupy(client, headers, system, sku, f"F03-NO-{i:03d}", qty=1)

    with ThreadPoolExecutor(max_workers=30) as ex:
        results = list(ex.map(_buy, range(100)))

    ok = [r for r in results if r.status_code == 200]
    fail = [r for r in results if r.status_code == 409]
    assert len(ok) == 10, f"成功数量必须 <= 10，实际 {len(ok)}"
    assert len(fail) == 90
    assert all(r.json()["code"] == 40910 for r in fail)

    # 终态：available=0，locked=10，无超卖（available 不得 < 0）
    inv = _stock(client, headers, merchant1, sku)
    assert inv["available"] == 0 and inv["locked"] == 10
    assert inv["available"] >= 0

    # 预占记录 10 条、流水 10 条（occupy）
    with test_db.engine.connect() as conn:
        res = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_reservation WHERE sku_id=:s"), {"s": sku}).scalar()
        logs = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_log WHERE sku_id=:s AND op_type='occupy'"),
            {"s": sku}).scalar()
    assert res == 10 and logs == 10

    # 成功者全部可释放 → 库存守恒回补（locked→available）
    winners = [r.json()["data"]["order_no"] for r in ok]
    for order_no in winners:
        r = _release(client, headers, system, sku, order_no, qty=1)
        assert r.status_code == 200, r.text
    inv = _stock(client, headers, merchant1, sku)
    assert inv["available"] == 10 and inv["locked"] == 0


# ============================================================
# 幂等：预占（重复请求）
# ============================================================
def test_occupy_idempotent(client, headers, system, stock_factory, test_db):
    """同一 order_no 重复预占：第二次幂等成功，库存只扣一次，log 唯一。"""
    sku = stock_factory(900104, 1001, 100)
    r1 = _occupy(client, headers, system, sku, "NO-REPEAT-01", qty=3)
    r2 = _occupy(client, headers, system, sku, "NO-REPEAT-01", qty=3)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()["data"]["available"] == r1.json()["data"]["available"] == 97

    with test_db.engine.connect() as conn:
        logs = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_log WHERE sku_id=:s AND op_type='occupy'"),
            {"s": sku}).scalar()
        res = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_reservation WHERE sku_id=:s"), {"s": sku}).scalar()
    assert logs == 1 and res == 1


# ============================================================
# 幂等：释放（重复释放）
# ============================================================
def test_release_idempotent(client, headers, system, stock_factory, test_db):
    """重复释放：第二次幂等成功，库存只回补一次。"""
    sku = stock_factory(900105, 1001, 10)
    _occupy(client, headers, system, sku, "NO-REL-01", qty=4)
    r1 = _release(client, headers, system, sku, "NO-REL-01", qty=4)
    r2 = _release(client, headers, system, sku, "NO-REL-01", qty=4)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["data"]["status"] == "RELEASED"
    assert r2.json()["data"]["available"] == r1.json()["data"]["available"] == 10
    # 重复释放后再次预占无残留
    r3 = _occupy(client, headers, system, sku, "NO-REL-02", qty=1)
    assert r3.status_code == 200 and r3.json()["data"]["available"] == 9

    with test_db.engine.connect() as conn:
        logs = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_log WHERE sku_id=:s AND op_type='release'"),
            {"s": sku}).scalar()
    assert logs == 1


# ============================================================
# 幂等：确认（重复确认）
# ============================================================
def test_confirm_idempotent(client, headers, merchant1, system, stock_factory, test_db):
    """重复确认：第二次幂等成功，locked→sold 只发生一次。"""
    sku = stock_factory(900106, 1001, 10)
    _occupy(client, headers, system, sku, "NO-CF-01", qty=4)
    r1 = _confirm(client, headers, system, sku, "NO-CF-01", qty=4)
    r2 = _confirm(client, headers, system, sku, "NO-CF-01", qty=4)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["data"]["status"] == "CONFIRMED"
    inv = _stock(client, headers, merchant1, sku)
    assert inv["locked"] == 0 and inv["sold"] == 4  # 只扣一次

    with test_db.engine.connect() as conn:
        logs = conn.execute(text(
            "SELECT COUNT(*) FROM inventory_log WHERE sku_id=:s AND op_type='confirm'"),
            {"s": sku}).scalar()
    assert logs == 1


# ============================================================
# 状态机冲突：已确认不可释放 / 已释放不可确认
# ============================================================
def test_confirm_then_release_conflict(client, headers, system, stock_factory):
    sku = stock_factory(900107, 1001, 10)
    _occupy(client, headers, system, sku, "NO-CFREL-01", qty=2)
    assert _confirm(client, headers, system, sku, "NO-CFREL-01", qty=2).status_code == 200
    r = _release(client, headers, system, sku, "NO-CFREL-01", qty=2)
    assert r.status_code == 409
    assert r.json()["code"] == 40900


def test_release_then_confirm_conflict(client, headers, system, stock_factory):
    sku = stock_factory(900108, 1001, 10)
    _occupy(client, headers, system, sku, "NO-RELCF-01", qty=2)
    assert _release(client, headers, system, sku, "NO-RELCF-01", qty=2).status_code == 200
    r = _confirm(client, headers, system, sku, "NO-RELCF-01", qty=2)
    assert r.status_code == 409
    assert r.json()["code"] == 40900


# ============================================================
# 参数校验 / 资源不存在
# ============================================================
def test_validation_and_not_found(client, headers, system, stock_factory):
    sku = stock_factory(900109, 1001, 10)
    # quantity=0 → 400
    r = client.post(f"/api/v1/internal/inventory/{sku}/occupy",
                    json={"order_no": "NO-V-01", "quantity": 0}, headers=headers(system))
    assert r.status_code == 400 and r.json()["code"] == 40001
    # order_no 空 → 400
    r = client.post(f"/api/v1/internal/inventory/{sku}/occupy",
                    json={"order_no": "", "quantity": 1}, headers=headers(system))
    assert r.status_code == 400
    # SKU 不存在 → 404
    r = _occupy(client, headers, system, 9001999, "NO-V-02")
    assert r.status_code == 404 and r.json()["code"] == 40400
    # 释放不存在的预占 → 404
    r = _release(client, headers, system, sku, "NO-V-NOTEXIST")
    assert r.status_code == 404 and r.json()["code"] == 40400


# ============================================================
# AUTH：库存权限（BUYER 全 403，内部接口不暴露）
# ============================================================
def test_buyer_no_inventory_access(client, headers, buyer, system, stock_factory):
    """买家无任何库存权限：内部接口与商家接口全部 403。"""
    sku = stock_factory(900110, 1001, 10)
    calls = [
        lambda: _occupy(client, headers, buyer, sku, "NO-BUYER-01"),
        lambda: _release(client, headers, buyer, sku, "NO-BUYER-01"),
        lambda: _confirm(client, headers, buyer, sku, "NO-BUYER-01"),
        lambda: client.get("/api/v1/inventory", headers=headers(buyer)),
        lambda: client.get("/api/v1/inventory/logs", headers=headers(buyer)),
        lambda: client.post(f"/api/v1/inventory/{sku}/adjust",
                            json={"delta": 1}, headers=headers(buyer)),
    ]
    for call in calls:
        r = call()
        assert r.status_code == 403, r.text
        assert r.json()["code"] == 40300


def test_merchant_cannot_call_internal(client, headers, merchant1, stock_factory):
    """商家无 inventory:reserve 权限 → 内部预占接口 403（内部接口不对外）。"""
    sku = stock_factory(900111, 1001, 10)
    r = _occupy(client, headers, merchant1, sku, "NO-MER-01")
    assert r.status_code == 403
    assert r.json()["code"] == 40300


# ============================================================
# 数据隔离：商家不能修改其他商户库存
# ============================================================
def test_merchant_cannot_adjust_others_stock(client, headers, merchant1, merchant2,
                                             stock_factory):
    """商家 2 不能盘点调整商家 1 的库存（403）；也不能查到商家 1 的库存。"""
    sku_m1 = stock_factory(900201, 1001, 10)   # 商家 1 的库存
    sku_m2 = stock_factory(900202, 1002, 20)   # 商家 2 的库存

    # 商家 2 调整商家 1 的库存 → 403（非本商家）
    r = client.post(f"/api/v1/inventory/{sku_m1}/adjust",
                    json={"delta": 5, "remark": "越权调整"}, headers=headers(merchant2))
    assert r.status_code == 403
    assert r.json()["code"] == 40300
    # 库存未被改动
    r = client.get("/api/v1/inventory", params={"sku_id": sku_m1}, headers=headers(merchant1))
    assert r.json()["data"]["items"][0]["available"] == 10

    # 商家 1 调整自己的库存 → 200
    r = client.post(f"/api/v1/inventory/{sku_m1}/adjust",
                    json={"delta": 5, "remark": "入库"}, headers=headers(merchant1))
    assert r.status_code == 200
    assert r.json()["data"]["available"] == 15

    # 查询隔离：商家 1 列表不含商家 2 的库存
    r = client.get("/api/v1/inventory", headers=headers(merchant1))
    ids = [i["sku_id"] for i in r.json()["data"]["items"]]
    assert sku_m2 not in ids
    assert sku_m1 in ids


# ============================================================
# 盘点调整（adjust）
# ============================================================
def test_adjust_flow(client, headers, merchant1, stock_factory, test_db):
    """盘点调整：正/负调整、调整后为负 409、delta=0 400、必须有操作记录。"""
    sku = stock_factory(900301, 1001, 10)
    # 正调整
    r = client.post(f"/api/v1/inventory/{sku}/adjust",
                    json={"delta": 8, "remark": "盘点入库"}, headers=headers(merchant1))
    assert r.status_code == 200
    assert r.json()["data"]["available"] == 18
    # 负调整
    r = client.post(f"/api/v1/inventory/{sku}/adjust",
                    json={"delta": -3, "remark": "损耗出库"}, headers=headers(merchant1))
    assert r.status_code == 200
    assert r.json()["data"]["available"] == 15
    # 调整后为负 → 409
    r = client.post(f"/api/v1/inventory/{sku}/adjust",
                    json={"delta": -100}, headers=headers(merchant1))
    assert r.status_code == 409
    assert r.json()["code"] == 40900
    # delta=0 → 400（参数校验）
    r = client.post(f"/api/v1/inventory/{sku}/adjust",
                    json={"delta": 0}, headers=headers(merchant1))
    assert r.status_code == 400
    # 操作记录（operator=商家用户名）
    with test_db.engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT op_type, quantity, operator, remark FROM inventory_log "
            "WHERE sku_id=:s AND op_type='adjust' ORDER BY id"), {"s": sku}).fetchall()
    assert len(rows) == 2
    assert rows[0] == ("adjust", 8, "u1001", "盘点入库")
    assert rows[1] == ("adjust", -3, "u1001", "损耗出库")


# ============================================================
# 库存流水（每次变动必写 log）
# ============================================================
def test_inventory_logs_trail(client, headers, system, merchant1, merchant2, stock_factory):
    """occupy/release/confirm/adjust 全链路流水可查（商家视角）；商家 2 查不到商家 1 的流水。"""
    sku = stock_factory(900302, 1001, 10)
    _occupy(client, headers, system, sku, "NO-LOG-01", qty=2)
    _confirm(client, headers, system, sku, "NO-LOG-01", qty=2)
    _occupy(client, headers, system, sku, "NO-LOG-02", qty=3)
    _release(client, headers, system, sku, "NO-LOG-02", qty=3)
    client.post(f"/api/v1/inventory/{sku}/adjust",
                json={"delta": 1, "remark": "盘点"}, headers=headers(merchant1))

    r = client.get("/api/v1/inventory/logs", params={"sku_id": sku}, headers=headers(merchant1))
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["total"] == 5
    types = [i["op_type"] for i in body["items"]]
    assert types == ["adjust", "release", "occupy", "confirm", "occupy"]  # 按 id 倒序

    # 数据隔离：商家 2 查不到商家 1 的流水（该 SKU 不属于商家 2 → total=0）
    r2 = client.get("/api/v1/inventory/logs", params={"sku_id": sku},
                    headers=headers(merchant2))
    assert r2.status_code == 200
    assert r2.json()["data"]["total"] == 0

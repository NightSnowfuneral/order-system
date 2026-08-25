"""F03 并发下单 —— 最终业务验收。

验收标准（需求文档 10.1）：多用户同时购买同一 SKU，不出现超卖。
角色：多个 BUYER（100 个独立用户并发，SKU 库存 10）。
必须验证：成功订单数 <= 10（success_quantity <= 库存）、available >= 0 无负数、
MySQL 原子扣减（无 -1/-2/-3）、库存流水与订单数量对齐、锁定库存正确。
"""
import uuid

from conftest import (BUYER_PERMS, _auth, concurrent_create_orders, count, db, new_sku,
                      q, stock, svc)

STOCK = 10
CONCURRENT = 100


def test_f03_concurrent_no_oversell(services, client, buyer_a, merchant_a):
    """100 个买家并发抢 10 件库存：绝不允许超卖。"""
    conn = db()
    try:
        sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                         svc(services, "inventory-service"),
                         f"F03并发-{uuid.uuid4().hex[:6]}", 19.90, STOCK, 1001)
        before = stock(conn, sku_id)
        assert before["available"] == STOCK and before["locked"] == 0

        tokens = [_auth(100 + i, ["BUYER"], BUYER_PERMS) for i in range(CONCURRENT)]
        results = concurrent_create_orders(client, tokens, svc(services, "order-service"),
                                           sku_id, qty=1)
        ok_results = [r for r in results if r[0]]
        success_qty = len(ok_results)
        assert 0 < success_qty <= STOCK, \
            f"成功购买数量必须在 (0, {STOCK}] 且不得超卖: {success_qty}"

        after = stock(conn, sku_id)
        # 最终一致性：available = 初始 - 成功数；locked = 成功数；sold 不变
        assert after["available"] == STOCK - success_qty, \
            f"可售库存应=初始-成功数: {after}"
        assert after["locked"] == success_qty, f"锁定库存应=成功数: {after}"
        assert after["sold"] == 0, f"未发货不应有已售: {after}"
        # 核心红线：任何情况库存不得为负
        for f in ("available", "locked", "sold"):
            assert after[f] >= 0, f"{f} 不得为负: {after}"

        # 成功订单 buyer 各不相同且归属正确（100 个独立用户）——按本次成功订单号精确核对
        ok_nos = [r[1] for r in ok_results]
        rows = q(conn, "SELECT order_no, user_id FROM order_db.orders WHERE order_no IN (%s)"
                       % ",".join(["%s"] * len(ok_nos)), tuple(ok_nos))
        assert len(rows) == success_qty, f"成功订单应全部落库: {rows}"
        uids = [uid for _no, uid in rows]
        assert len(set(uids)) == success_qty, f"成功订单应归属 {success_qty} 个不同买家: {uids}"
        for _no, uid in rows:
            assert uid >= 100 and uid < 100 + CONCURRENT, f"订单归属非法用户: {uid}"

        # 失败请求必须是库存不足明确错误（业务码 40910，不是系统异常）
        fail_codes = set()
        for _ok, _no, _http, biz in results:
            if not _ok and biz is not None:
                fail_codes.add(biz)
        assert fail_codes <= {40910}, f"失败请求应均为库存不足(40910): {fail_codes}"

        # 库存流水对齐：OCCUPY 条数 == 成功数（无多余扣减）
        occupies = count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log "
                               "WHERE sku_id=%s AND op_type='OCCUPY'", (sku_id,))
        assert occupies == success_qty, f"预占流水应等于成功数: {occupies} != {success_qty}"
    finally:
        conn.close()

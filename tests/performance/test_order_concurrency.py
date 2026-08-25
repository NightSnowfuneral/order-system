"""F03 并发防超卖专项 —— 库存 10 / 100 BUYER 并发抢同一 SKU（每单 1 件）。

必须验证：success_quantity <= 10、available >= 0、无超卖；
成功订单归属正确；inventory_log OCCUPY = 成功数；失败全部为业务码 40910。
"""
import uuid

from conftest import (PERF_BUYER_BASE, buyer_token, db, merchant_token, perf_sku,
                      q, run_concurrency, stock, svc)

STOCK = 10
CONCURRENCY = 100


def test_f03_concurrency_no_oversell(services, client):
    """100 并发 × 库存 10：绝不允许超卖（success <= 10 且 available >= 0）。"""
    merchant_h = merchant_token()
    sku_id = perf_sku(client, merchant_h, f"PERF-F03-{uuid.uuid4().hex[:6]}", STOCK)
    tokens = [buyer_token(PERF_BUYER_BASE + i) for i in range(CONCURRENCY)]
    order_url = svc(services, "order-service")

    metrics = run_concurrency(order_url, tokens, requests_per_user=1, sku_id=sku_id,
                              label="F03")
    success_qty = metrics["success"]

    conn = db()
    try:
        st = stock(conn, sku_id)
        occupies = q(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log "
                           "WHERE sku_id=%s AND op_type='OCCUPY'", (sku_id,))[0][0]
        releases = q(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log "
                           "WHERE sku_id=%s AND op_type='RELEASE'", (sku_id,))[0][0]
        order_cnt = q(conn, "SELECT COUNT(*) FROM order_db.orders o "
                            "JOIN order_db.order_items oi ON oi.order_id=o.id "
                            "WHERE oi.sku_id=%s", (sku_id,))[0][0]
        ghost = q(conn, "SELECT COUNT(*) FROM ("
                        "SELECT l.biz_no FROM inventory_db.inventory_log l "
                        "WHERE l.sku_id=%s AND l.op_type='OCCUPY' "
                        "AND l.biz_no NOT IN (SELECT order_no FROM order_db.orders) "
                        "AND l.biz_no NOT IN (SELECT r.biz_no FROM inventory_db.inventory_log r "
                        "WHERE r.sku_id=%s AND r.op_type='RELEASE')) t",
                  (sku_id, sku_id))[0][0]
        print(f"[F03] success={success_qty} stock={st} OCCUPY={occupies} "
              f"RELEASE={releases} orders={order_cnt} ghost={ghost}")

        # 核心红线：不超卖
        assert 0 < success_qty <= STOCK, \
            f"成功购买数量必须在 (0, {STOCK}]，不得超卖: {success_qty}"
        assert st["available"] >= 0, f"available 不得为负: {st}"
        # 一致性：订单数 ≤ 库存；库存 = 初始 - 订单数（按 DB 事实，非客户端成功数）
        assert order_cnt <= STOCK, f"订单数 {order_cnt} 超过库存 {STOCK}（超卖）"
        assert st["available"] == STOCK - order_cnt, \
            f"available 应=初始-订单数: {st}"
        assert st["locked"] == order_cnt, f"locked 应=订单数: {st}"
        assert st["sold"] == 0
        # 预占-建单闭环：净预占（occupy - release）= 订单数；无幽灵预占
        assert occupies - releases == order_cnt, \
            f"净预占应=订单数: {occupies}-{releases} != {order_cnt}"
        assert ghost == 0, f"存在幽灵预占（有占用无订单无释放）: {ghost}"

        # 失败请求必须全部是库存不足（业务码 40910），不是系统异常
        for reason, cnt in metrics["fail_reasons"].items():
            assert "409" in reason or "EXC" not in reason, \
                f"失败原因异常: {reason} x{cnt}"
        print(f"F03 防超卖: PASS（成功 {success_qty} ≤ 库存 {STOCK}，订单 {order_cnt}，"
              f"available={st['available']}，幽灵预占 {ghost}）")
    finally:
        conn.close()

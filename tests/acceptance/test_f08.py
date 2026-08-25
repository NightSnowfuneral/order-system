"""F08 超时取消 —— 最终业务验收。

验收标准（需求文档 10.1）：待支付订单超时后自动取消，库存回补。
角色：SYSTEM。
必须验证：PENDING_PAYMENT（超过 30 分钟）→ CANCELLED、库存正确释放；
重复执行定时任务不重复释放库存/不重复修改订单/不重复事件；
BUYER 与 MERCHANT 不能调用系统超时接口（仅 SYSTEM）。
"""
import uuid

from conftest import (count, create_order, db, new_sku, q, stock, svc)

PRICE = 30.00


def _expired_order(services, client, buyer_a, merchant_a, name, qty=2):
    """创建 PENDING_PAYMENT 订单并把 expire_at 回拨 31 分钟（模拟超时）。"""
    conn = db()
    sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                     svc(services, "inventory-service"), name, PRICE, 50, 1001)
    order_no, _ = create_order(client, buyer_a, svc(services, "order-service"), sku_id, qty)
    # 直接修改超时时间模拟"创建超过 30 分钟"（测试数据准备）
    q(conn, "UPDATE order_db.orders SET expire_at = UTC_TIMESTAMP() - INTERVAL 31 MINUTE "
            "WHERE order_no=%s", (order_no,))
    return order_no, sku_id, qty


def test_f08_timeout_cancel_single(services, client, buyer_a, merchant_a, sys_h):
    """单订单超时取消：PENDING_PAYMENT → CANCELLED、库存回补。"""
    conn = db()
    try:
        order_no, sku_id, qty = _expired_order(services, client, buyer_a, merchant_a,
                                               f"F08超时-{uuid.uuid4().hex[:6]}")
        before = stock(conn, sku_id)
        assert before["locked"] == qty, f"下单后应锁定 {qty}: {before}"

        r = client.post(f"{svc(services, 'order-service')}/api/v1/internal/orders/"
                        f"{order_no}/timeout-cancel", headers=sys_h)
        assert r.status_code == 200, f"超时取消失败: {r.text}"

        rows = q(conn, "SELECT status, cancelled_at FROM order_db.orders WHERE order_no=%s",
                 (order_no,))
        assert rows[0][0] == "CANCELLED", f"状态应 CANCELLED: {rows}"
        assert rows[0][1] is not None, "应记录取消时间"
        after = stock(conn, sku_id)
        assert after["available"] == before["available"] + qty, f"可售应回补: {after}"
        assert after["locked"] == before["locked"] - qty, f"锁定应释放: {after}"

        # 重复执行：幂等，不重复释放
        r2 = client.post(f"{svc(services, 'order-service')}/api/v1/internal/orders/"
                         f"{order_no}/timeout-cancel", headers=sys_h)
        assert r2.status_code == 200, f"重复执行应幂等: {r2.text}"
        final = stock(conn, sku_id)
        assert final == after, f"重复超时取消不得重复释放: {final}"
        rel = count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log WHERE sku_id=%s "
                          "AND op_type='RELEASE' AND biz_no=%s", (sku_id, order_no))
        assert rel == 1, f"释放流水应恰 1 条: {rel}"
        # 事件不重复：OrderCancelled outbox 恰 1 条
        ev = count(conn, "SELECT COUNT(*) FROM order_db.outbox_events "
                         "WHERE event_type='OrderCancelled' AND aggregate_id=%s", (order_no,))
        assert ev == 1, f"OrderCancelled 事件应恰 1 条: {ev}"
    finally:
        conn.close()


def test_f08_cancel_expired_batch_idempotent(services, client, buyer_a, merchant_a, sys_h):
    """批量任务重复执行：目标订单只取消一次、库存只回补一次。"""
    conn = db()
    try:
        order_no, sku_id, qty = _expired_order(services, client, buyer_a, merchant_a,
                                               f"F08批量-{uuid.uuid4().hex[:6]}")
        for i in range(2):  # 同一任务连续触发两次
            r = client.post(f"{svc(services, 'order-service')}/api/v1/internal/orders/"
                            f"cancel-expired", headers=sys_h)
            assert r.status_code == 200, f"第 {i+1} 次批量任务失败: {r.text}"

        assert order_status_now(conn, order_no) == "CANCELLED", "批量任务应取消目标订单"
        st = stock(conn, sku_id)
        assert st["locked"] == 0, f"锁定库存应全部释放: {st}"
        assert st["available"] == 50, f"可售库存应完整回补: {st}"
        rel = count(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log WHERE sku_id=%s "
                          "AND op_type='RELEASE' AND biz_no=%s", (sku_id, order_no))
        assert rel == 1, f"释放流水应恰 1 条（两次任务不重复释放）: {rel}"
    finally:
        conn.close()


def test_f08_buyer_merchant_cannot_timeout_cancel(services, client, buyer_a, merchant_a,
                                                  sys_h):
    """超时取消是 SYSTEM 内部能力：BUYER/MERCHANT → 403。"""
    order_no, sku_id, qty = _expired_order(services, client, buyer_a, merchant_a,
                                           f"F08权限-{uuid.uuid4().hex[:6]}")
    for headers in (buyer_a, merchant_a):
        r = client.post(f"{svc(services, 'order-service')}/api/v1/internal/orders/"
                        f"{order_no}/timeout-cancel", headers=headers)
        assert r.status_code == 403, f"非 SYSTEM 调用应 403: {r.status_code} {r.text}"
    # 订单仍未被取消（仅 SYSTEM 可操作）
    assert order_status_now(db(), order_no) == "PENDING_PAYMENT", "订单不得被非 SYSTEM 取消"


def order_status_now(conn, order_no):
    rows = q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_no,))
    return rows[0][0] if rows else None

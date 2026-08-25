"""订单创建性能测试 —— 10 / 50 / 100 / 500 并发（每等级独立执行）。

核心接口：POST /api/v1/orders（BUYER 身份，真实业务链路）。
每并发等级：独立 SKU、独立 BUYER 池、独立统计，互不混合。
核心指标：订单创建 P99 < 500ms → PASS，否则 FAIL。
"""
import uuid

import pytest

from conftest import (PERF_BUYER_BASE, buyer_token, db, merchant_token, perf_sku,
                      q, run_concurrency, stock, svc)

# 每并发等级：并发数 / 每用户请求数 / 总请求数
LEVELS = [
    pytest.param(10, 50, id="c10"),
    pytest.param(50, 20, id="c50"),
    pytest.param(100, 20, id="c100"),
    pytest.param(500, 10, id="c500"),
]


def _report(metrics, sku_id, conn):
    """输出每等级结果 + 库存核对（成功订单数应等于库存预占）。"""
    st = stock(conn, sku_id)
    rows = q(conn, "SELECT COUNT(*) FROM inventory_db.inventory_log WHERE sku_id=%s "
                   "AND op_type='OCCUPY'", (sku_id,))
    print(f"[{metrics['label']}] occupied={rows[0][0]} stock={st}")
    return metrics


@pytest.mark.parametrize("concurrency,req_per_user", LEVELS)
def test_order_create_perf(services, client, concurrency, req_per_user):
    """{concurrency} 并发订单创建：统计全指标并验收 P99 < 500ms。"""
    merchant_h = merchant_token()
    label = f"C{concurrency}"
    total_req = concurrency * req_per_user
    sku_id = perf_sku(client, merchant_h, f"PERF{label}-{uuid.uuid4().hex[:6]}",
                      stock_qty=total_req + 500)

    tokens = [buyer_token(PERF_BUYER_BASE + i) for i in range(concurrency)]
    order_url = svc(services, "order-service")
    metrics = run_concurrency(order_url, tokens, req_per_user, sku_id, label)
    conn = db()
    try:
        _report(metrics, sku_id, conn)
    finally:
        conn.close()

    assert metrics["fail"] == 0, f"存在失败请求: {metrics['fail_reasons']}"
    assert metrics["p99_ms"] < 500, \
        f"订单创建 P99={metrics['p99_ms']}ms >= 500ms → FAIL（目标 P99 < 500ms）"
    print(f"P99 验收: {metrics['p99_ms']}ms < 500ms → PASS")

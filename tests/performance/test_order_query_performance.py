"""百万级订单查询性能测试（依赖 seed_million_orders.py 先执行）。

验证：分页（page=1/10/100/1000）、状态筛选（5 种）、详情、P95/P99、
数据隔离（BUYER 只见自己、MERCHANT 只见本商户）、分页正确性。
"""
import statistics
import time

import pytest

from conftest import (MILLION_BUYER_UID, buyer_token, db, merchant_token, q, svc)

SEED_TARGET = 1_000_000
PAGE_SIZES = [1, 10, 100, 1000]
REPEATS = 5


def _check_seeded():
    conn = db()
    try:
        rows = q(conn, "SELECT COUNT(*) FROM order_db.orders WHERE order_no LIKE 'SOPERF%%'")
        return rows[0][0]
    finally:
        conn.close()


def _stats(latencies_ms):
    latencies_ms.sort()
    n = len(latencies_ms)
    return {
        "avg_ms": round(statistics.mean(latencies_ms), 1),
        "p95_ms": round(latencies_ms[int(n * 0.95)] if n else 0, 1),
        "p99_ms": round(latencies_ms[int(n * 0.99)] if n else 0, 1),
        "max_ms": round(latencies_ms[-1], 1) if n else 0,
    }


def _measure(fn, repeats=REPEATS):
    lat = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        r = fn()
        lat.append((time.perf_counter() - t0) * 1000)
    return r, _stats(lat)


def test_million_paging_and_filter(services, client):
    """百万数据分页 + 状态筛选：正确性 + P95/P99（BUYER uid=500001 视角）。"""
    have = _check_seeded()
    if have < SEED_TARGET:
        pytest.skip(f"SOPERF 订单 {have} < {SEED_TARGET}，请先执行 "
                    f"python tests/performance/seed_million_orders.py")

    order_url = svc(services, "order-service")
    h = buyer_token(MILLION_BUYER_UID)

    # ---- 分页：page=1/10/100/1000（page_size=20）----
    prev_ids = None
    for page in PAGE_SIZES:
        resp, st = _measure(lambda p=page: client.get(
            f"{order_url}/api/v1/orders?page={p}&page_size=20", headers=h))
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert len(data["items"]) == 20 and data["page"] == page, \
            f"page={page} 分页错误: {data['page']} / {len(data['items'])}"
        ids = {it["order_no"] for it in data["items"]}
        if prev_ids is not None:
            assert prev_ids.isdisjoint(ids), f"page={page} 与前一页重叠"
        prev_ids = ids
        print(f"[分页] page={page} P95={st['p95_ms']}ms P99={st['p99_ms']}ms "
              f"max={st['max_ms']}ms total={data['total']}")

    # ---- 状态筛选（5 种状态）----
    # 注：seed 的 user_id=500001+(n%10) 与状态 ELT(n%5) 耦合，uid 视角下状态分布
    # 不全（uid=500001 全为 PENDING_PAYMENT）——按状态从 DB 取真实存在的组合测。
    conn = db()
    try:
        status_users = {}
        for status in ("PENDING_PAYMENT", "PENDING_SHIPMENT", "SHIPPED", "COMPLETED",
                       "CANCELLED"):
            rows = q(conn, "SELECT user_id FROM order_db.orders WHERE order_no LIKE "
                           "'SOPERF%%' AND status=%s LIMIT 1", (status,))
            assert rows, f"seed 无 {status} 订单"
            status_users[status] = rows[0][0]
    finally:
        conn.close()
    for status, uid in status_users.items():
        h_s = buyer_token(uid)
        resp, st = _measure(lambda s=status: client.get(
            f"{order_url}/api/v1/orders?status={s}&page=1&page_size=20", headers=h_s))
        assert resp.status_code == 200
        items = resp.json()["data"]["items"]
        assert len(items) > 0, f"status={status} 无结果"
        assert all(it["status"] == status for it in items), f"status={status} 结果状态错误"
        print(f"[筛选] status={status} uid={uid} rows={len(items)} "
              f"P95={st['p95_ms']}ms P99={st['p99_ms']}ms")


def test_million_detail_and_merchant_view(services, client):
    """百万数据：详情查询性能 + 商家视角列表 + 数据隔离。"""
    have = _check_seeded()
    if have < SEED_TARGET:
        pytest.skip("SOPERF 数据不足，请先执行 seed_million_orders.py")

    order_url = svc(services, "order-service")
    conn = db()
    try:
        rows = q(conn, "SELECT order_no, user_id FROM order_db.orders "
                       "WHERE order_no LIKE 'SOPERF%%' AND status='COMPLETED' "
                       "ORDER BY id DESC LIMIT 1")
        assert rows, "无 SOPERF 订单（应已 seed）"
        order_no, owner_uid = rows[0]
    finally:
        conn.close()

    # 详情（含明细/状态日志/物流聚合）：真实业务详情链路（用订单归属买家）
    h = buyer_token(owner_uid)
    resp, st = _measure(lambda: client.get(f"{order_url}/api/v1/orders/{order_no}", headers=h))
    assert resp.status_code == 200, resp.text
    det = resp.json()["data"]
    assert det["order_no"] == order_no and len(det["items"]) >= 1 and det["status_logs"]
    print(f"[详情] P95={st['p95_ms']}ms P99={st['p99_ms']}ms items={len(det['items'])}")

    # 商家视角：merchant_id=500001 列表（隔离：只能看到本商户订单）
    mh = merchant_token(uid=9002, merchant_id=500001)
    resp, st = _measure(lambda: client.get(
        f"{order_url}/api/v1/orders?page=1&page_size=20", headers=mh))
    assert resp.status_code == 200
    items = resp.json()["data"]["items"]
    assert items, "MERCHANT 500001 应看到本商户订单"
    assert all(it["merchant_id"] == 500001 for it in items), "商家视角出现他商户订单"
    print(f"[商家列表] rows={len(items)} P95={st['p95_ms']}ms P99={st['p99_ms']}ms")

    # 数据隔离：普通 BUYER(uid=1) 列表不得包含百万订单；MERCHANT_A 列表同样不含
    h1 = buyer_token(1)
    resp = client.get(f"{order_url}/api/v1/orders?page=1&page_size=50", headers=h1)
    nos = {it["order_no"] for it in resp.json()["data"]["items"]}
    assert not any(n.startswith("SOPERF") for n in nos), "BUYER(uid=1) 不应看到百万订单"
    ma = merchant_token()  # merchant_id=1001
    resp = client.get(f"{order_url}/api/v1/orders?page=1&page_size=50", headers=ma)
    nos = {it["order_no"] for it in resp.json()["data"]["items"]}
    assert not any(n.startswith("SOPERF") for n in nos), "MERCHANT(1001) 不应看到他商户订单"
    # 跨商户详情不可见
    r = client.get(f"{order_url}/api/v1/orders/{order_no}", headers=ma)
    assert r.status_code in (403, 404), f"跨商户详情应拒绝: {r.status_code}"
    print("[隔离] BUYER/MERCHANT 隔离验证通过")

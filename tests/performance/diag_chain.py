"""链路拆分诊断：定位下单全链路慢在哪一环。

对比三个环节（10 并发 × 每路 10 次）：
A. GET product /api/v1/internal/skus/{id}        —— SKU 校验（只读查询）
B. POST inventory /api/v1/internal/inventory/{id}/occupy —— 库存预占（行锁 UPDATE + 事务）
C. POST order /api/v1/orders                      —— 全链路（幂等预查 + A + B + 本地事务 ×2）

结论写入 logs/diag-chain.json。仅诊断定位，不判 PASS/FAIL。
"""
import json
import statistics
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest

from conftest import JWT_SECRET, buyer_token, merchant_token, perf_sku, svc

ROOT = Path(__file__).resolve().parent.parent.parent
LOG_DIR = ROOT / "logs"


def _system_token():
    """同 order-service ServiceClient 的自签 SYSTEM token（product:view / inventory:reserve）。"""
    sys.path.insert(0, str(ROOT / "shared" / "src"))
    from shared.auth import USER_TOKEN, create_token
    from shared.security import PERM, ROLE_SYSTEM
    return {"Authorization": f"Bearer " + create_token(
        {"user_id": 999, "username": "diag", "roles": [ROLE_SYSTEM],
         "permissions": [PERM.PRODUCT_VIEW, PERM.INVENTORY_RESERVE],
         "token_type": USER_TOKEN}, JWT_SECRET)}


def _bench(method, url, headers, body_factory, n_threads, per_thread, label):
    """并发基准：每线程独立 httpx.Client，避免客户端连接池排队掩盖服务端真实耗时。"""
    lat = []
    fails = []
    lock = threading.Lock()

    def _one(idx):
        hdrs = headers[idx] if isinstance(headers, list) else headers
        c = httpx.Client(timeout=30)
        try:
            for k in range(per_thread):
                t0 = time.perf_counter()
                try:
                    body = body_factory(idx, k) if body_factory else None
                    r = c.request(method, url, json=body, headers=hdrs)
                    if r.status_code != 200:
                        with lock:
                            fails.append(f"HTTP {r.status_code}: {r.text[:100]}")
                except Exception as exc:  # noqa: BLE001 网络级异常
                    with lock:
                        fails.append(f"{type(exc).__name__}: {exc}")
                with lock:
                    lat.append((time.perf_counter() - t0) * 1000)
        finally:
            c.close()

    threads = [threading.Thread(target=_one, args=(i,), daemon=True)
               for i in range(n_threads)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - t0
    lat.sort()
    n = len(lat)
    out = {
        "label": label,
        "requests": n, "fails": len(fails), "fail_samples": fails[:3],
        "wall_s": round(wall, 1), "qps": round(n / wall, 1) if wall else 0,
        "avg_ms": round(statistics.mean(lat), 1) if lat else 0,
        "p50_ms": round(lat[int(n * .50)] if n else 0, 1),
        "p95_ms": round(lat[int(n * .95)] if n else 0, 1),
        "p99_ms": round(lat[int(n * .99)] if n else 0, 1),
        "max_ms": round(lat[-1], 1) if n else 0,
    }
    print(json.dumps(out, ensure_ascii=False))
    return out


def test_diag_chain(services, client):
    mh = merchant_token()
    sku_id = perf_sku(client, mh, f"链路诊断{int(time.time())}", stock_qty=2000)
    h = _system_token()
    results = {}

    prod = svc(services, "product-service")
    inv = svc(services, "inventory-service")
    order_url = svc(services, "order-service")

    # A. product get_sku（SYSTEM 身份直调内部端点，只读）
    results["A_get_sku"] = _bench(
        "GET", f"{prod}/api/v1/internal/skus/{sku_id}", h, None, 10, 10, "A-get_sku")

    # B. inventory occupy（每次独立 order_no，幂等键无冲突）
    counter = [0]

    def occ_body(idx, k):  # noqa: ARG001 并发计数用闭包
        counter[0] += 1
        return {"order_no": f"DIAG-{counter[0]:05d}", "quantity": 1}

    results["B_occupy"] = _bench(
        "POST", f"{inv}/api/v1/internal/inventory/{sku_id}/occupy", h, occ_body,
        10, 10, "B-occupy")

    # C. 全链路下单（BUYER 身份，走 gateway 同款 order 服务端点）
    tokens = [buyer_token(10000 + i) for i in range(10)]

    def ord_body(idx, k):  # noqa: ARG001
        return {"client_request_id": f"DIAG-{uuid.uuid4().hex}",
                "items": [{"sku_id": sku_id, "quantity": 1}],
                "receiver_name": "链路诊断", "receiver_phone": "13800138000",
                "receiver_address": "上海市浦东新区", "remark": "diag"}

    results["C_order_full"] = _bench(
        "POST", f"{order_url}/api/v1/orders", tokens, ord_body, 10, 10, "C-order-full")

    out_f = LOG_DIR / "diag-chain.json"
    out_f.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n诊断结果已写入 {out_f}")

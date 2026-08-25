"""连接复用对比诊断：keep-alive vs 每次新建连接。

假设：order-service ServiceClient 用 httpx.request()（每次新建 TCP），
而 A/B 直测用 keep-alive 连接池 —— 若新建连接在 Windows Docker NAT 下
每次需数秒，则全链路慢的根因即连接建立。
"""
import json
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest

from conftest import buyer_token, merchant_token, perf_sku, svc
from diag_chain import _system_token

ROOT = Path(__file__).resolve().parent.parent.parent


def _bench_new_conn(method, url, headers, body_factory, n_threads, per_thread, label):
    """每请求新建 httpx.Client（模拟 ServiceClient.httpx.request 行为）。"""
    lat = []
    fails = []
    lock = threading.Lock()

    def _one(idx):
        hdrs = headers[idx] if isinstance(headers, list) else headers
        for k in range(per_thread):
            t0 = time.perf_counter()
            try:
                body = body_factory(idx, k) if body_factory else None
                with httpx.Client(timeout=30) as c:
                    r = c.request(method, url, json=body, headers=hdrs)
                if r.status_code != 200:
                    with lock:
                        fails.append(f"HTTP {r.status_code}: {r.text[:80]}")
            except Exception as exc:  # noqa: BLE001
                with lock:
                    fails.append(f"{type(exc).__name__}: {exc}")
            with lock:
                lat.append((time.perf_counter() - t0) * 1000)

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
    out = {"label": label, "requests": n, "fails": len(fails),
           "wall_s": round(wall, 1), "qps": round(n / wall, 1) if wall else 0,
           "avg_ms": round(sum(lat) / n, 1) if n else 0,
           "p50_ms": round(lat[int(n * .50)] if n else 0, 1),
           "p95_ms": round(lat[int(n * .95)] if n else 0, 1),
           "p99_ms": round(lat[int(n * .99)] if n else 0, 1),
           "max_ms": round(lat[-1], 1) if n else 0,
           "fail_samples": fails[:3]}
    print(json.dumps(out, ensure_ascii=False))
    return out


def test_conn_reuse(services, client):
    mh = merchant_token()
    sku_id = perf_sku(client, mh, f"连接诊断{int(time.time())}", stock_qty=2000)
    h = _system_token()
    prod = svc(services, "product-service")
    inv = svc(services, "inventory-service")
    results = {}

    # A2: get_sku 每次新建连接（10 并发 × 5 次）
    results["A2_get_sku_new_conn"] = _bench_new_conn(
        "GET", f"{prod}/api/v1/internal/skus/{sku_id}", h, None, 10, 5, "A2-new-conn")

    # B2: occupy 每次新建连接（10 并发 × 5 次）
    counter = [0]

    def occ_body(idx, k):  # noqa: ARG001
        counter[0] += 1
        return {"order_no": f"CONN-{counter[0]:05d}", "quantity": 1}

    results["B2_occupy_new_conn"] = _bench_new_conn(
        "POST", f"{inv}/api/v1/internal/inventory/{sku_id}/occupy", h, occ_body,
        10, 5, "B2-new-conn")

    out_f = ROOT / "logs" / "diag-conn.json"
    out_f.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n连接复用诊断结果已写入 {out_f}")

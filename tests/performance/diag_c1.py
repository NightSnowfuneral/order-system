"""C 环节 1 并发 × 20 次：单连接流式压测。

若尖刺消失（全部 ~250ms）→ 尖刺来自连接重建（Windows Docker 网络栈
对新建 TCP 的秒级延迟）；若仍有尖刺 → 与连接数无关的偶发网络事件。
"""
import json
import time
import uuid
from pathlib import Path

import httpx
import pytest

from conftest import buyer_token, merchant_token, perf_sku, svc

ROOT = Path(__file__).resolve().parent.parent.parent


def test_c_single_conn(services, client):
    mh = merchant_token()
    sku_id = perf_sku(client, mh, f"C1对比{int(time.time())}", stock_qty=500)
    order_url = svc(services, "order-service")
    tok = buyer_token(10000)

    lat = []
    with httpx.Client(timeout=30) as c:  # 单连接复用
        for k in range(20):
            t0 = time.perf_counter()
            r = c.post(f"{order_url}/api/v1/orders", json={
                "client_request_id": f"DIAG1-{uuid.uuid4().hex}",
                "items": [{"sku_id": sku_id, "quantity": 1}],
                "receiver_name": "C1", "receiver_phone": "13800138000",
                "receiver_address": "上海市浦东新区", "remark": "diag-c1",
            }, headers=tok)
            assert r.status_code == 200, r.text
            lat.append((time.perf_counter() - t0) * 1000)

    lat.sort()
    n = len(lat)
    out = {"label": "C-1x20", "avg_ms": round(sum(lat) / n, 1),
           "p50_ms": round(lat[int(n * .50)], 1), "p95_ms": round(lat[int(n * .95)], 1),
           "p99_ms": round(lat[int(n * .99)], 1), "max_ms": round(lat[-1], 1),
           "all_ms": [round(x, 1) for x in lat]}
    print(json.dumps(out, ensure_ascii=False))
    (ROOT / "logs" / "diag-c1.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

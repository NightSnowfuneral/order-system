"""C 环节 5 并发对比：验证尾部尖刺是否随并发网络争用变化（5 vs 10 并发）。

同时采集 MySQL digest 增量，确认 4s 尖刺不在数据库层。
"""
import json
import time
import uuid
from pathlib import Path

import pytest

from conftest import buyer_token, merchant_token, perf_sku, svc
from diag_c_only import _digest_snapshot
from diag_chain import _bench

ROOT = Path(__file__).resolve().parent.parent.parent


def test_c_5concurrency(services, client):
    mh = merchant_token()
    sku_id = perf_sku(client, mh, f"C5对比{int(time.time())}", stock_qty=2000)
    order_url = svc(services, "order-service")
    tokens = [buyer_token(10000 + i) for i in range(5)]

    before = _digest_snapshot()

    def ord_body(idx, k):  # noqa: ARG001
        return {"client_request_id": f"DIAG-{uuid.uuid4().hex}",
                "items": [{"sku_id": sku_id, "quantity": 1}],
                "receiver_name": "C5对比", "receiver_phone": "13800138000",
                "receiver_address": "上海市浦东新区", "remark": "diag-c5"}

    m = _bench("POST", f"{order_url}/api/v1/orders", tokens, ord_body, 5, 10, "C-5x10")

    after = _digest_snapshot()
    delta = []
    for sql, a in after.items():
        b = before.get(sql)
        if b and a["count"] != b["count"]:
            delta.append({"schema": a["schema"], "sql": sql,
                          "exec": a["count"] - b["count"],
                          "sum_s": round(a["sum_s"] - b["sum_s"], 2),
                          "avg_ms": a["avg_ms"], "max_ms": a["max_ms"]})
    delta.sort(key=lambda x: -x["sum_s"])
    out = {"latency": m, "stmt_delta": delta[:8]}
    out_f = ROOT / "logs" / "diag-c5.json"
    out_f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n5 并发对比结果已写入 {out_f}")

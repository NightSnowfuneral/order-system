"""C 环节专项：全链路下单 10 并发 × 每路 5 次。

前后采集 performance_schema digest 增量，定位 7.2s/请求中
order-service 进程内每个 SQL 语句的真实耗时（含 inventory_db 的 occupy 语句）。
"""
import json
import time
import uuid
from pathlib import Path

import pytest

from conftest import buyer_token, db, merchant_token, perf_sku, q, svc
from diag_chain import _bench

ROOT = Path(__file__).resolve().parent.parent.parent


def _digest_snapshot():
    conn = db()
    try:
        rows = q(conn, """
            SELECT SCHEMA_NAME, DIGEST_TEXT, COUNT_STAR,
                   ROUND(SUM_TIMER_WAIT / 1e12, 2), ROUND(AVG_TIMER_WAIT / 1e9, 1),
                   ROUND(MAX_TIMER_WAIT / 1e9, 1)
            FROM performance_schema.events_statements_summary_by_digest
            WHERE SCHEMA_NAME IN ('order_db', 'inventory_db', 'product_db')
              AND COUNT_STAR > 0
            ORDER BY SUM_TIMER_WAIT DESC LIMIT 25
        """)
        return {r[1]: {"schema": r[0], "count": r[2], "sum_s": r[3],
                       "avg_ms": r[4], "max_ms": r[5]} for r in rows}
    finally:
        conn.close()


def test_c_only(services, client):
    mh = merchant_token()
    sku_id = perf_sku(client, mh, f"C专测{int(time.time())}", stock_qty=2000)
    order_url = svc(services, "order-service")
    tokens = [buyer_token(10000 + i) for i in range(10)]

    before = _digest_snapshot()

    def ord_body(idx, k):  # noqa: ARG001
        return {"client_request_id": f"DIAG-{uuid.uuid4().hex}",
                "items": [{"sku_id": sku_id, "quantity": 1}],
                "receiver_name": "C专测", "receiver_phone": "13800138000",
                "receiver_address": "上海市浦东新区", "remark": "diag-c"}

    m = _bench("POST", f"{order_url}/api/v1/orders", tokens, ord_body, 10, 5, "C-10x5")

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
    out = {"latency": m, "stmt_delta": delta}
    out_f = ROOT / "logs" / "diag-c-digest.json"
    out_f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n语句耗时增量已写入 {out_f}")

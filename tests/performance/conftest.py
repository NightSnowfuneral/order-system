"""性能与稳定性测试 —— 共享设施（真实 7 服务 + 真实 MySQL/RabbitMQ/Redis）。

- 服务：子进程 uvicorn（与验收一致），LOG_LEVEL=WARNING 避免日志成为瓶颈。
- 身份：真实 JWT（BUYER/MERCHANT），BUYER 池 uid=10000+i（500 个）。
- 数据：每并发等级独立 SKU（库存=请求总数+余量）；防超卖 SKU 库存 10。
- 统计：run_concurrency 返回 total/success/fail/error_rate/qps/avg/p50/p95/p99/max。
"""
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import pymysql
import pytest

ROOT = Path(__file__).resolve().parent.parent.parent

SERVICES = {
    "gateway": (8000, "gateway", "gateway_db"),
    "product-service": (8001, "product-service", "product_db"),
    "inventory-service": (8002, "inventory-service", "inventory_db"),
    "order-service": (8003, "order-service", "order_db"),
    "payment-service": (8004, "payment-service", "payment_db"),
    "logistics-service": (8005, "logistics-service", "logistics_db"),
    "after-sale-service": (8006, "after-sale-service", "after_sale_db"),
}

_DB_TMPL = "mysql+pymysql://root:root123@127.0.0.1:3307/{db}?charset=utf8mb4"
MYSQL = dict(host="127.0.0.1", port=3307, user="root", password="root123", charset="utf8mb4")
JWT_SECRET = "ecommerce-order-jwt-secret-0123456789abcdef"

BUYER_PERMS = [
    "product:view", "order:create", "order:view_self", "order:cancel_self",
    "order:confirm_self", "payment:create", "payment:view_self",
    "logistics:view_self", "after_sale:create", "after_sale:return_ship",
    "after_sale:view_self",
]
MERCHANT_PERMS = [
    "product:create", "product:update", "product:view", "inventory:view",
    "inventory:adjust", "order:view_merchant", "order:ship",
    "after_sale:audit", "after_sale:receive",
]

PERF_BUYER_BASE = 10000      # 性能 BUYER 池 uid 起点
PERF_MERCHANT_UID = 9001     # 性能 MERCHANT（复用 seed merchant001 的 merchant_id=1001）
PERF_MERCHANT_ID = 1001
MILLION_BUYER_UID = 500001   # 百万级数据买家视角用户


def _token(uid, roles, permissions, merchant_id=None):
    sys.path.insert(0, str(ROOT / "shared" / "src"))
    from shared.auth import USER_TOKEN, create_token
    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(permissions), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        JWT_SECRET,
    )


def buyer_token(uid):
    return {"Authorization": f"Bearer {_token(uid, ['BUYER'], BUYER_PERMS)}"}


def merchant_token(uid=PERF_MERCHANT_UID, merchant_id=PERF_MERCHANT_ID):
    return {"Authorization": f"Bearer {_token(uid, ['MERCHANT'], MERCHANT_PERMS, merchant_id)}"}


def svc(services, name):
    return f"http://127.0.0.1:{services[name]}"


# ================================================================ 服务生命周期
@pytest.fixture(scope="session")
def services():
    """启动全部 7 服务（性能测试 session 级一次启动）。"""
    procs = []
    try:
        for name, (port, _dir, db_name) in SERVICES.items():
            env = {**os.environ, "APP_NAME": name, "LOG_LEVEL": "WARNING",
                   "DB_URL": _DB_TMPL.format(db=db_name),
                   "JWT_SECRET": JWT_SECRET,
                   "DB_POOL_SIZE": "10", "DB_MAX_OVERFLOW": "10"}
            log_f = open(ROOT / "logs" / f"perf-{name}.log", "a", encoding="utf-8")
            p = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", str(port)],
                cwd=ROOT / "services" / _dir, env=env,
                stdout=log_f, stderr=log_f,
            )
            procs.append((name, port, p))
        ready = {}
        deadline = time.time() + 60
        while time.time() < deadline and len(ready) < len(procs):
            for name, port, _p in procs:
                if name in ready:
                    continue
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.5).status_code == 200:
                        ready[name] = port
                except httpx.HTTPError:
                    pass
            time.sleep(0.3)
        if set(ready) != set(SERVICES):
            raise RuntimeError(f"服务未全部就绪: {set(SERVICES) - set(ready)}")
        time.sleep(2)
        yield ready
    finally:
        for _n, _p, p in procs:
            p.terminate()
        for _n, _p, p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


@pytest.fixture(scope="session")
def client(services):
    return httpx.Client(timeout=60)


# ================================================================ 数据库
def db():
    return pymysql.connect(autocommit=True, **MYSQL)


def q(conn, sql, args=None):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def stock(conn, sku_id):
    rows = q(conn, "SELECT available, locked, sold FROM inventory_db.inventory WHERE sku_id=%s",
             (sku_id,))
    return {"available": rows[0][0], "locked": rows[0][1], "sold": rows[0][2]} if rows else None


# ================================================================ 数据准备
def perf_sku(client, merchant_h, name, stock_qty, merchant_id=PERF_MERCHANT_ID):
    """创建商品(SKU)并设置库存（真实 API：product 创建 + publish + inventory adjust）。"""
    r = client.post(f"{svc_url(client, 'product-service')}/api/v1/products/spu", json={
        "name": name, "category_id": 1,
        "skus": [{"name": name, "sale_attrs": {"color": uuid.uuid4().hex[:6]}, "price": 9.90}],
    }, headers=merchant_h)
    assert r.status_code == 200, f"创建商品失败: {r.text}"
    spu = r.json()["data"]
    r = client.post(f"{svc_url(client, 'product-service')}/api/v1/products/spu/{spu['id']}/publish",
                    headers=merchant_h)
    assert r.status_code == 200, f"上架失败: {r.text}"
    sku_id = spu["skus"][0]["id"]
    with db() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO inventory_db.inventory "
            "(sku_id, sku_no, merchant_id, available, locked, sold, version, created_at, updated_at) "
            "VALUES (%s, %s, %s, 0, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP()) "
            "ON DUPLICATE KEY UPDATE sku_no=VALUES(sku_no)",
            (sku_id, spu["skus"][0]["sku_no"], merchant_id))
    adjust_stock(client, merchant_h, sku_id, delta=stock_qty)
    return sku_id


def svc_url(client, name):
    """从默认端口构造服务地址（客户端已在 services fixture 就绪后使用）。"""
    return f"http://127.0.0.1:{SERVICES[name][0]}"


def adjust_stock(client, merchant_h, sku_id, delta):
    r = client.post(f"{svc_url(client, 'inventory-service')}/api/v1/inventory/{sku_id}/adjust",
                    json={"delta": delta, "remark": "perf setup"}, headers=merchant_h)
    assert r.status_code == 200, f"设置库存失败: {r.text}"
    return r.json()["data"]


# ================================================================ 并发压测引擎
def run_concurrency(order_url, tokens, requests_per_user, sku_id, label,
                    timeout=60):
    """并发下单压测：len(tokens) 路并发，每路串行 requests_per_user 次。

    每线程独立 httpx.Client（避免共享连接池排队掩盖服务端真实耗时）。
    返回指标 dict（供报告输出），并打印 JSON 结果。
    """
    total = len(tokens) * requests_per_user
    results = {}
    lock = threading.Lock()
    latencies = []
    fail_reasons = {}
    t0 = time.time()

    def _one(idx, tok):
        c = httpx.Client(timeout=timeout)
        try:
            for k in range(requests_per_user):
                t1 = time.perf_counter()
                try:
                    r = c.post(f"{order_url}/api/v1/orders", json={
                        "client_request_id": f"PERF-{label}-{idx}-{k}-{uuid.uuid4().hex}",
                        "items": [{"sku_id": sku_id, "quantity": 1}],
                        "receiver_name": f"性能买家{idx}", "receiver_phone": "13800138000",
                        "receiver_address": "上海市浦东新区", "remark": label,
                    }, headers=tok)
                    ok = r.status_code == 200
                    reason = f"HTTP {r.status_code}" if not ok else None
                except Exception as exc:  # noqa: BLE001 网络级异常
                    ok = False
                    reason = f"EXC {type(exc).__name__}: {exc}"
                t2 = time.perf_counter()
                with lock:
                    latencies.append((t2 - t1) * 1000)
                    if not ok:
                        fail_reasons[reason] = fail_reasons.get(reason, 0) + 1
        finally:
            c.close()
        with lock:
            results[idx] = True

    threads = [threading.Thread(target=_one, args=(i, tok), daemon=True)
               for i, tok in enumerate(tokens)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=600)
    wall = time.time() - t0

    latencies.sort()
    n = len(latencies)
    fail = sum(fail_reasons.values())
    metrics = {
        "label": label,
        "concurrency": len(tokens),
        "total": total,
        "success": n - fail,
        "fail": fail,
        "error_rate": round(fail / total * 100, 2) if total else 0,
        "qps": round(total / wall, 1) if wall else 0,
        "avg_ms": round(statistics.mean(latencies), 1) if latencies else 0,
        "p50_ms": round(latencies[int(n * 0.50)] if n else 0, 1),
        "p95_ms": round(latencies[int(n * 0.95)] if n else 0, 1),
        "p99_ms": round(latencies[int(n * 0.99)] if n else 0, 1),
        "max_ms": round(latencies[-1], 1) if n else 0,
        "fail_reasons": fail_reasons,
    }
    print(json.dumps(metrics, ensure_ascii=False))
    return metrics

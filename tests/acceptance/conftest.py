"""F01-F10 最终业务验收 —— 共享设施。

运行环境：真实 7 服务（子进程 uvicorn）+ 真实 MySQL / RabbitMQ / Redis。
- 身份：token 由 create_token 签发（与生产一致的 JWT_SECRET 签名），角色权限按
  seed 装配（BUYER 11 项 / MERCHANT 9 项 / SYSTEM 15 项）—— 越权调用即真实权限拒绝。
- 数据准备：每个 F 项创建独立商品/SKU/库存（product 真实 API + 库存行初始化 +
  adjust 真实 API），避免测试间数据污染。
- 数据库轮询：pymysql autocommit=True（避免 REPEATABLE READ 快照看不到
  其他事务（relay/consumer）提交的新状态）。
"""
import hashlib
import hmac
import json
import os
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

# 服务（name -> (端口, 目录名, 专属 schema)）—— 阶段0红线：7 服务独立 DB，禁止跨库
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
SIGN_SECRET = "dev-callback-sign-secret"

# seed role_permissions 装配（与 database/init/02-seed-data.sql 一致）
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
SYSTEM_PERMS = [
    "inventory:reserve", "inventory:release", "inventory:confirm",
    "order:cancel", "order:confirm", "order:view", "payment:callback",
    "logistics:create", "logistics:view", "logistics:sync", "system:job",
    "system:mq", "system:sync", "order:refund", "payment:refund",
]

# ================================================================ 服务生命周期
@pytest.fixture(scope="session")
def services():
    """启动全部 7 服务（session 级：10 个 F 项共用一次启动）。"""
    procs = []
    try:
        for name, (port, _dir, db_name) in SERVICES.items():
            env = {**os.environ, "APP_NAME": name, "LOG_LEVEL": "WARNING",
                   "DB_URL": _DB_TMPL.format(db=db_name),
                   "JWT_SECRET": JWT_SECRET}
            log_f = open(ROOT / "logs" / f"acceptance-{name}.log", "a", encoding="utf-8")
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
        time.sleep(2)  # 等 consumer/relay 线程完成首轮声明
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
    return httpx.Client(timeout=15)


def svc(services, name):
    return f"http://127.0.0.1:{services[name]}"


# ================================================================ 身份（真实 JWT 签名）
def _token(uid, roles, permissions, merchant_id=None):
    sys.path.insert(0, str(ROOT / "shared" / "src"))
    from shared.auth import USER_TOKEN, create_token
    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(permissions), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        JWT_SECRET,
    )


def _auth(uid, roles, perms, merchant_id=None):
    return {"Authorization": f"Bearer {_token(uid, roles, perms, merchant_id)}"}


@pytest.fixture(scope="session")
def buyer_a():
    """BUYER_A：seed buyer001（uid=1），角色权限与 seed 装配一致。"""
    return _auth(1, ["BUYER"], BUYER_PERMS)


@pytest.fixture(scope="session")
def buyer_b():
    """BUYER_B：seed buyer002（uid=2）。"""
    return _auth(2, ["BUYER"], BUYER_PERMS)


@pytest.fixture(scope="session")
def merchant_a():
    """MERCHANT_A：seed merchant001（uid=1001, merchant_id=1001）。"""
    return _auth(1001, ["MERCHANT"], MERCHANT_PERMS, merchant_id=1001)


@pytest.fixture(scope="session")
def merchant_b():
    """MERCHANT_B：独立商家（uid=2001, merchant_id=2001），用于数据隔离验证。"""
    return _auth(2001, ["MERCHANT"], MERCHANT_PERMS, merchant_id=2001)


@pytest.fixture(scope="session")
def sys_h():
    """SYSTEM：系统内部身份（支付回调/超时任务/MQ）。"""
    return _auth(999, ["SYSTEM"], SYSTEM_PERMS)


def sign_cb(payment_no, trade_no, amount, result, timestamp):
    canonical = f"{payment_no}|{trade_no}|{amount}|{result}|{timestamp}"
    return hmac.new(SIGN_SECRET.encode(), canonical.encode(), hashlib.sha256).hexdigest()


# ================================================================ 数据库
def db():
    return pymysql.connect(autocommit=True, **MYSQL)


def q(conn, sql, args=None):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def wait_until(pred, timeout=15.0, interval=0.4, msg="等待超时"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError(msg)


def stock(conn, sku_id):
    rows = q(conn, "SELECT available, locked, sold FROM inventory_db.inventory WHERE sku_id=%s",
             (sku_id,))
    return {"available": rows[0][0], "locked": rows[0][1], "sold": rows[0][2]} if rows else None


def order_status(conn, order_no):
    rows = q(conn, "SELECT status FROM order_db.orders WHERE order_no=%s", (order_no,))
    return rows[0][0] if rows else None


def order_row(conn, order_no):
    rows = q(conn, "SELECT order_no, user_id, merchant_id, status, total_amount, "
                   "freight_amount, expire_at FROM order_db.orders WHERE order_no=%s", (order_no,))
    return rows[0] if rows else None


def wait_order_status(conn, order_no, status, timeout=15.0):
    return wait_until(lambda: order_status(conn, order_no) == status, timeout=timeout,
                      msg=f"订单 {order_no} 未达状态 {status}")


def count(conn, sql, args=None):
    return q(conn, sql, args)[0][0]


# ================================================================ 数据准备
def new_sku(client, merchant_h, product_url, inventory_url, name, price, stock_qty, merchant_id):
    """创建商品(SKU)并设置库存（真实 API：product 创建 + inventory adjust）。

    返回 sku_id。库存行不存在时先初始化（product 建档后由库存域初始化，
    SQL 仅做测试前置准备；实际库存值一律通过 adjust 真实 API 设置）。
    """
    r = client.post(f"{product_url}/api/v1/products/spu", json={
        "name": name, "category_id": 1,
        "skus": [{"name": name, "sale_attrs": {"color": uuid.uuid4().hex[:6]}, "price": price}],
    }, headers=merchant_h)
    assert r.status_code == 200, f"创建商品失败: {r.text}"
    spu = r.json()["data"]
    # 领域规则：新建商品默认 OFF_SALE，必须上架才可购买（真实 API）
    r = client.post(f"{product_url}/api/v1/products/spu/{spu['id']}/publish", headers=merchant_h)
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
    adjust_stock(client, merchant_h, sku_id, delta=stock_qty, url=inventory_url)
    return sku_id


def adjust_stock(client, merchant_h, sku_id, delta, url="http://127.0.0.1:8002"):
    r = client.post(f"{url}/api/v1/inventory/{sku_id}/adjust",
                    json={"delta": delta, "remark": "acceptance setup"}, headers=merchant_h)
    assert r.status_code == 200, f"设置库存失败: {r.text}"
    return r.json()["data"]


def create_order(client, buyer_h, order_url, sku_id, qty, receiver_name="张三",
                 receiver_phone="13800138000", prefix="ACC", trace=None):
    headers = dict(buyer_h)
    if trace:
        headers["X-Request-ID"] = trace
    r = client.post(f"{order_url}/api/v1/orders", json={
        "client_request_id": f"{prefix}-{uuid.uuid4().hex[:10]}",
        "items": [{"sku_id": sku_id, "quantity": qty}],
        "receiver_name": receiver_name, "receiver_phone": receiver_phone,
        "receiver_address": "上海市浦东新区", "remark": "acceptance",
    }, headers=headers)
    assert r.status_code == 200, f"下单失败: {r.text}"
    data = r.json()["data"]
    return data["order_no"], data["total_amount"]


def pay_and_callback(client, buyer_h, sys_h, payment_url, order_no, amount):
    r = client.post(f"{payment_url}/api/v1/payments",
                    json={"order_no": order_no, "method": "wechat", "amount": amount},
                    headers=buyer_h)
    assert r.status_code == 200, f"发起支付失败: {r.text}"
    payment_no = r.json()["data"]["payment_no"]
    callback(client, sys_h, payment_url, payment_no, amount, f"cb-{uuid.uuid4().hex[:12]}")
    return payment_no


def callback(client, sys_h, payment_url, payment_no, amount, callback_id, result="success"):
    trade_no = f"T-{uuid.uuid4().hex[:10]}"
    ts = int(time.time())
    body = {
        "callback_id": callback_id, "payment_no": payment_no, "trade_no": trade_no,
        "amount": amount, "result": result, "timestamp": ts,
        "sign": sign_cb(payment_no, trade_no, amount, result, ts),
    }
    r = client.post(f"{payment_url}/api/v1/payments/callback", json=body, headers=sys_h)
    assert r.status_code == 200, f"支付回调失败: {r.text}"
    return body


def ship_order(client, merchant_h, order_url, order_no, tracking_no=None,
               carrier="顺丰速运", retries=3):
    """发货（真实 API）：下游物流服务偶发慢响应（内部客户端 3s 超时）会返回 503。

    物流创建幂等（order_no 唯一，重复发货返回已有物流单），对 503 做有界重试；
    其余状态（403/404/409）为确定性结果，立即返回。最终必须发货成功。
    """
    tracking_no = tracking_no or f"SF-{uuid.uuid4().hex[:8]}"
    r = None
    for _ in range(retries):
        r = client.post(f"{order_url}/api/v1/orders/{order_no}/ship",
                        json={"carrier": carrier, "tracking_no": tracking_no},
                        headers=merchant_h)
        if r.status_code == 200 or r.status_code != 503:
            break
        time.sleep(1)
    assert r is not None and r.status_code == 200, f"发货失败: {r.text if r else 'no response'}"
    return r


# 并发下单（F03）
def concurrent_create_orders(client, tokens, order_url, sku_id, qty):
    """多线程并发下单。返回 [(ok, order_no|None, http_status, biz_code|None)]。

    并发场景使用专用 client（宽松超时 90s）——100 路并发时共享 session client
    的 15s 超时会被服务端排队放大而误报超时（测试环境因素，非业务错误）。
    """
    results = {}
    lock = threading.Lock()
    c = httpx.Client(timeout=90)

    def _one(i, tok):
        try:
            r = c.post(f"{order_url}/api/v1/orders", json={
                "client_request_id": f"CONC-{uuid.uuid4().hex}",
                "items": [{"sku_id": sku_id, "quantity": qty}],
                "receiver_name": "并发买家", "receiver_phone": "13800138000",
                "receiver_address": "上海市浦东新区", "remark": "f03-concurrent",
            }, headers=tok)
            ok = r.status_code == 200
            order_no = r.json()["data"]["order_no"] if ok else None
            biz = r.json().get("code") if not ok else None
            with lock:
                results[i] = (ok, order_no, r.status_code, biz)
        except Exception as exc:  # 网络级异常记失败
            with lock:
                results[i] = (False, None, -1, str(exc))

    threads = [threading.Thread(target=_one, args=(i, tok)) for i, tok in enumerate(tokens)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    c.close()
    return [results[i] for i in range(len(tokens))]

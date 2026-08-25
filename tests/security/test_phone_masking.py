"""阶段18：手机号脱敏 —— 单元 + API 级安全测试。

覆盖（提示词第十五节）：
1. mask_phone 单元规则：normal / none / empty / invalid / already_masked / +86 前缀；
2. API 级：创建订单返回、订单列表（F10）、订单详情 的 receiver_phone 全部脱敏；
3. 数据库仍保存真实手机号（不改库）；
4. Swagger /openapi.json 响应 schema 不含完整手机号；
5. 日志安全：order-service 源码日志调用不含手机号参数。

只覆盖当前实际存在的接口（物流/售后响应无手机号字段，不虚构测试）。
"""
import re
import uuid
from pathlib import Path

import pytest

from shared.masking import mask_phone

# 复用 tests/acceptance/conftest.py 的普通辅助函数（sys.path 由本目录 conftest 注入）
from acceptance.conftest import create_order, db, new_sku, q, svc  # noqa: E402

REAL_PHONE = "13800138000"
MASKED_PHONE = "138****8000"


# ================= 单元测试：mask_phone =================

def test_phone_mask_normal():
    """11 位手机号：保留前 3、隐藏中间 4、保留后 4。"""
    assert mask_phone("13812345678") == "138****5678"
    assert mask_phone("13900001234") == "139****1234"
    assert mask_phone("13800138000") == "138****8000"


def test_phone_mask_none():
    assert mask_phone(None) is None


def test_phone_mask_empty():
    assert mask_phone("") == ""


def test_phone_mask_invalid():
    """非标准输入：不抛异常、不泄露完整号码。"""
    assert mask_phone("123") == "****"          # 过短 → 全掩码
    assert "123" not in mask_phone("123")
    m = mask_phone("021-12345678")               # 座机格式 → 脱敏
    assert m.count("*") >= 4 and "12345678" not in m
    m2 = mask_phone("138123456789")              # 12 位 → 脱敏
    assert m2.count("*") >= 4 and "138123456789" not in m2


def test_phone_mask_already_masked():
    """已脱敏输入：原样返回，不重复处理。"""
    assert mask_phone("138****5678") == "138****5678"
    assert mask_phone(MASKED_PHONE) == MASKED_PHONE


def test_phone_mask_prefix_and_separators():
    """+86 前缀与分隔符：提取数字后按 11 位规则脱敏。"""
    assert mask_phone("+86 138 1234 5678") == "138****5678"
    assert mask_phone("0086-13900001234") == "139****1234"


# ================= API 级测试（真实 7 服务） =================

def _create_masked_order(services, client, buyer_a, merchant_a):
    """创建一笔订单并返回 (order_no, sku_id)。"""
    sku_id = new_sku(client, merchant_a, svc(services, "product-service"),
                     svc(services, "inventory-service"),
                     f"脱敏-{uuid.uuid4().hex[:6]}", 100.0, 10, 1001)
    order_no, _amount = create_order(client, buyer_a, svc(services, "order-service"),
                                     sku_id, 1, receiver_phone=REAL_PHONE)
    return order_no, sku_id


def test_api_phone_mask(services, client, buyer_a, merchant_a):
    """创建返回 / 订单详情 / 订单列表（F10）：receiver_phone 全部脱敏，数据库保持真实值。"""
    conn = db()
    try:
        order_no, sku_id = _create_masked_order(services, client, buyer_a, merchant_a)
        order_url = svc(services, "order-service")

        # 1) 创建订单响应（OrderDetailOut）：直接 POST 断言返回体
        r = client.post(f"{order_url}/api/v1/orders", json={
            "client_request_id": f"mask-{uuid.uuid4().hex}",
            "items": [{"sku_id": sku_id, "quantity": 1}],
            "receiver_name": "张三",
            "receiver_phone": REAL_PHONE,
            "receiver_address": "北京市海淀区",
        }, headers=buyer_a)
        assert r.status_code == 200, r.text
        assert r.json()["data"]["receiver_phone"] == MASKED_PHONE

        # 2) 订单详情
        d = client.get(f"{order_url}/api/v1/orders/{order_no}", headers=buyer_a).json()["data"]
        assert d["receiver_phone"] == MASKED_PHONE, d["receiver_phone"]

        # 3) 订单列表（F10）
        page = client.get(f"{order_url}/api/v1/orders", headers=buyer_a).json()["data"]
        hit = [i for i in page["items"] if i["order_no"] == order_no]
        assert hit and hit[0]["receiver_phone"] == MASKED_PHONE, page["items"]

        # 4) 数据库仍保存真实手机号（未修改）
        rows = q(conn, "SELECT receiver_phone FROM order_db.orders WHERE order_no=%s", (order_no,))
        assert rows[0][0] == REAL_PHONE, f"数据库必须保持真实手机号: {rows[0][0]}"
    finally:
        conn.close()


def test_api_phone_mask_openapi_no_full_phone(services, client):
    """Swagger /openapi.json 响应 schema 不含完整手机号示例。"""
    r = client.get(f"{svc(services, 'order-service')}/openapi.json")
    assert r.status_code == 200
    assert REAL_PHONE not in r.text
    # 全项目 openapi 响应均不得含完整手机号
    for svc_name in ("product-service", "inventory-service", "order-service",
                     "payment-service", "logistics-service", "after-sale-service"):
        rr = client.get(f"{svc(services, svc_name)}/openapi.json")
        assert rr.status_code == 200
        assert REAL_PHONE not in rr.text, f"{svc_name} openapi 泄露完整手机号"


def test_api_phone_mask_logs_no_full_phone():
    """日志安全：order-service 全部日志调用不含手机号参数（静态检查）。"""
    root = Path(__file__).resolve().parents[2]  # 项目根
    service_dir = root / "services" / "order-service" / "app"
    leaked = []
    for py in service_dir.rglob("*.py"):
        for lineno, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"logger\.(info|debug|warning|error|exception)\(", line) and \
               re.search(r"phone|receiver", line, re.IGNORECASE):
                leaked.append(f"{py.relative_to(root)}:{lineno}: {line.strip()}")
    assert not leaked, f"日志中不得打印手机号:\n" + "\n".join(leaked)

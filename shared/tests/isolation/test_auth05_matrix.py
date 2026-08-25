"""AUTH05 越权保护端到端矩阵（FastAPI 端点 + require_permission + DataScope + 真实 MySQL）。

必须防止的 8 类越权：
1. BUYER 访问其他 BUYER 订单（行级）        → 只返回自己的行
2. BUYER 访问商家订单接口                    → 403
3. BUYER 发货                                → 403
4. BUYER 审核售后                            → 403
5. MERCHANT 确认收货                         → 403
6. MERCHANT 调用支付回调                     → 403
7. 普通用户调用 SYSTEM 接口                  → 403
8. MERCHANT 访问其他 MERCHANT 数据（行级）   → 只返回自己商家的行
"""
import uuid

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table, select, text

from shared.auth import USER_TOKEN, create_token, require_permission
from shared.exceptions import register_exception_handlers
from shared.response import success
from shared.security import (
    PERM,
    ROLE_BUYER,
    ROLE_MERCHANT,
    ROLE_SYSTEM,
    BuyerDataScope,
    MerchantDataScope,
    SystemDataScope,
)

SECRET = "test-auth05-secret-0123456789abcdef"
TABLE = "t_sec_matrix_order"
_SEED = [
    ("M-B1-M1001", 1, 1001), ("M-B1-M1002", 1, 1002),
    ("M-B2-M1001", 2, 1001), ("M-B3-M1002", 3, 1002),
]

BUYER_PERMS = [PERM.ORDER_VIEW_SELF, PERM.ORDER_CREATE, PERM.ORDER_CONFIRM_SELF]
MERCHANT_PERMS = [PERM.ORDER_VIEW_MERCHANT, PERM.ORDER_SHIP, PERM.AFTER_SALE_AUDIT]
SYSTEM_PERMS = [PERM.PAYMENT_CALLBACK, PERM.SYSTEM_JOB]


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def _token(uid, roles, perms, merchant_id=None):
    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(perms), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        SECRET,
    )


BUYER1 = _token(1, [ROLE_BUYER], BUYER_PERMS)
BUYER2 = _token(2, [ROLE_BUYER], BUYER_PERMS)
MERCHANT1001 = _token(1001, [ROLE_MERCHANT], MERCHANT_PERMS, merchant_id=1001)
MERCHANT1002 = _token(1002, [ROLE_MERCHANT], MERCHANT_PERMS, merchant_id=1002)
SYSTEM = _token(999, [ROLE_SYSTEM], SYSTEM_PERMS)


@pytest.fixture(scope="module")
def matrix_table(db_manager):
    with db_manager.engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))
        conn.execute(text(
            f"CREATE TABLE {TABLE} ("
            "id BIGINT AUTO_INCREMENT PRIMARY KEY, order_no VARCHAR(32) NOT NULL, "
            "buyer_id BIGINT NOT NULL, merchant_id BIGINT NOT NULL, "
            "UNIQUE KEY uq_sec_matrix_no (order_no))"
        ))
        for no, buyer, merchant in _SEED:
            conn.execute(
                text(f"INSERT INTO {TABLE} (order_no, buyer_id, merchant_id) VALUES (:no, :b, :m)"),
                {"no": no, "b": buyer, "m": merchant},
            )
    yield
    with db_manager.engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))


def _make_app(db_manager):
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/orders")
    def my_orders(_: dict = Depends(require_permission(SECRET, PERM.ORDER_VIEW_SELF)),
                  db=Depends(db_manager.get_db)):
        scope = BuyerDataScope(_)
        tbl = Table(TABLE, MetaData(), autoload_with=db.get_bind())
        rows = db.execute(select(tbl.c.order_no).where(scope.where(tbl.c.buyer_id))).scalars().all()
        return success(sorted(rows))

    @app.get("/merchant/orders")
    def merchant_orders(_: dict = Depends(require_permission(SECRET, PERM.ORDER_VIEW_MERCHANT)),
                        db=Depends(db_manager.get_db)):
        scope = MerchantDataScope(_)
        tbl = Table(TABLE, MetaData(), autoload_with=db.get_bind())
        rows = db.execute(select(tbl.c.order_no).where(scope.where(tbl.c.merchant_id))).scalars().all()
        return success(sorted(rows))

    @app.post("/ship")
    def ship(_: dict = Depends(require_permission(SECRET, PERM.ORDER_SHIP))):
        return success({"shipped": True})

    @app.post("/after-sale/audit")
    def audit(_: dict = Depends(require_permission(SECRET, PERM.AFTER_SALE_AUDIT))):
        return success({"audited": True})

    @app.post("/order/confirm")
    def confirm(_: dict = Depends(require_permission(SECRET, PERM.ORDER_CONFIRM_SELF))):
        return success({"confirmed": True})

    @app.post("/internal/payment/callback")
    def callback(_: dict = Depends(require_permission(SECRET, PERM.PAYMENT_CALLBACK))):
        return success({"ok": True})

    @app.get("/internal/system-job")
    def system_job(_: dict = Depends(require_permission(SECRET, PERM.SYSTEM_JOB))):
        SystemDataScope(_)  # 仅内部服务身份；SYSTEM 角色由权限依赖保证
        return success({"ok": True})

    return app


@pytest.fixture(scope="module")
def client(db_manager, matrix_table):
    return TestClient(_make_app(db_manager))


def _get(client, path, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.get(path, headers=headers)


def _post(client, path, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(path, headers=headers)


# ---------------- 1/8：BUYER 不能看其他 BUYER 订单（行级隔离） ----------------
def test_auth05_buyer_sees_only_own_orders(client):
    r = _get(client, "/orders", BUYER1)
    assert r.status_code == 200
    assert r.json()["data"] == ["M-B1-M1001", "M-B1-M1002"]  # buyer2/3 的行不可见

    r = _get(client, "/orders", BUYER2)
    assert r.status_code == 200
    assert r.json()["data"] == ["M-B2-M1001"]


# ---------------- 2/8：BUYER 不能访问商家订单接口 ----------------
def test_auth05_buyer_cannot_access_merchant_endpoint(client):
    r = _get(client, "/merchant/orders", BUYER1)
    assert r.status_code == 403
    assert r.json()["code"] == 40300


# ---------------- 3/8：BUYER 不能发货 ----------------
def test_auth05_buyer_cannot_ship(client):
    r = _post(client, "/ship", BUYER1)
    assert r.status_code == 403


# ---------------- 4/8：BUYER 不能审核售后 ----------------
def test_auth05_buyer_cannot_audit_after_sale(client):
    r = _post(client, "/after-sale/audit", BUYER1)
    assert r.status_code == 403


# ---------------- 5/8：MERCHANT 不能确认收货 ----------------
def test_auth05_merchant_cannot_confirm_receipt(client):
    r = _post(client, "/order/confirm", MERCHANT1001)
    assert r.status_code == 403


# ---------------- 6/8：MERCHANT 不能调用支付回调 ----------------
def test_auth05_merchant_cannot_call_payment_callback(client):
    for token in (MERCHANT1001, BUYER1):
        r = _post(client, "/internal/payment/callback", token)
        assert r.status_code == 403
    assert _post(client, "/internal/payment/callback", SYSTEM).status_code == 200


# ---------------- 7/8：普通用户不能调用 SYSTEM 接口 ----------------
def test_auth05_normal_user_cannot_call_system_endpoint(client):
    for token in (BUYER1, MERCHANT1001):
        r = _get(client, "/internal/system-job", token)
        assert r.status_code == 403
    assert _get(client, "/internal/system-job", SYSTEM).status_code == 200
    # 无 token
    assert _get(client, "/internal/system-job").status_code == 401


# ---------------- 8/8：MERCHANT 不能看其他 MERCHANT 数据（行级隔离） ----------------
def test_auth05_merchant_sees_only_own_merchant_rows(client):
    r = _get(client, "/merchant/orders", MERCHANT1001)
    assert r.status_code == 200
    assert r.json()["data"] == ["M-B1-M1001", "M-B2-M1001"]  # merchant1002 的订单不可见

    r = _get(client, "/merchant/orders", MERCHANT1002)
    assert r.status_code == 200
    assert r.json()["data"] == ["M-B1-M1002", "M-B3-M1002"]

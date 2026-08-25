"""AUTH03 权限：统一依赖 require_permission() 的角色-权限矩阵。

覆盖越权保护清单中的接口权限层：
- BUYER 访问商家订单接口 / BUYER 发货 / BUYER 审核售后 → 403
- MERCHANT 确认收货 / MERCHANT 调用支付回调 → 403
- 普通用户调用 SYSTEM 接口 → 403
- SYSTEM 角色可访问系统接口
"""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from shared import errors
from shared.auth import USER_TOKEN, create_token, require_permission
from shared.exceptions import register_exception_handlers
from shared.security import PERM

SECRET = "test-auth03-secret-0123456789abcdef"

# 与 database/init/02-seed-data.sql role_permissions 一致的权限装配
BUYER_PERMS = [PERM.PRODUCT_VIEW, PERM.ORDER_CREATE, PERM.ORDER_VIEW_SELF, PERM.ORDER_CANCEL_SELF,
               PERM.ORDER_CONFIRM_SELF, PERM.PAYMENT_CREATE, PERM.PAYMENT_VIEW_SELF, PERM.LOGISTICS_VIEW_SELF,
               PERM.AFTER_SALE_CREATE, PERM.AFTER_SALE_RETURN_SHIP, PERM.AFTER_SALE_VIEW_SELF]
MERCHANT_PERMS = [PERM.PRODUCT_CREATE, PERM.PRODUCT_UPDATE, PERM.PRODUCT_VIEW,
                  PERM.INVENTORY_VIEW, PERM.INVENTORY_ADJUST, PERM.ORDER_VIEW_MERCHANT,
                  PERM.ORDER_SHIP,
                  PERM.AFTER_SALE_AUDIT, PERM.AFTER_SALE_RECEIVE]
SYSTEM_PERMS = [PERM.INVENTORY_RESERVE, PERM.INVENTORY_RELEASE, PERM.INVENTORY_CONFIRM,
                PERM.ORDER_CANCEL, PERM.ORDER_CONFIRM, PERM.ORDER_VIEW,
                PERM.PAYMENT_CALLBACK, PERM.LOGISTICS_CREATE, PERM.LOGISTICS_VIEW, PERM.LOGISTICS_SYNC,
                PERM.SYSTEM_JOB, PERM.SYSTEM_MQ, PERM.SYSTEM_SYNC]


def _token(uid, roles, perms, merchant_id=None):
    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(perms), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        SECRET,
    )


def _make_app():
    """业务端点矩阵：每个端点对应一个权限。"""
    app = FastAPI()
    register_exception_handlers(app)

    # 注册带 Depends 的端点（闭包绑定 perm）
    for path, perm in [
        ("/buyer/orders", PERM.ORDER_VIEW_SELF),     # 买家视角订单查询
        ("/merchant/orders", PERM.ORDER_VIEW_MERCHANT),  # 商家视角订单查询
        ("/ship", PERM.ORDER_SHIP),                  # 商家发货
        ("/after-sale/audit", PERM.AFTER_SALE_AUDIT),  # 商家审核售后
        ("/order/confirm", PERM.ORDER_CONFIRM_SELF), # 买家确认收货
        ("/payment/view_self", PERM.PAYMENT_VIEW_SELF),  # 买家查询自己的支付
        ("/payment/callback", PERM.PAYMENT_CALLBACK),  # 支付回调（内部）
        ("/order/view", PERM.ORDER_VIEW),            # 内部：服务间订单查询（SYSTEM）
        ("/logistics/view_self", PERM.LOGISTICS_VIEW_SELF),  # 买家查询自己的物流
        ("/logistics/sync", PERM.LOGISTICS_SYNC),    # 物流状态同步（内部）
        ("/logistics/create", PERM.LOGISTICS_CREATE),  # 内部：发货创建物流单
        ("/logistics/view", PERM.LOGISTICS_VIEW),    # 内部：服务间物流查询（SYSTEM）
        ("/system/job", PERM.SYSTEM_JOB),            # 定时任务（内部）
    ]:
        def _handler(perm=perm):
            def _h(_: dict = Depends(require_permission(SECRET, perm))):
                return {"ok": True}
            return _h
        app.add_api_route(path, _handler(), methods=["GET"])

    @app.get("/orders-sys-or-merchant")
    def sys_or_merchant(_: dict = Depends(require_permission(SECRET, PERM.ORDER_VIEW_MERCHANT,
                                                             roles=["MERCHANT", "SYSTEM"]))):
        return {"ok": True}

    return app


def _get(client, path, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.get(path, headers=headers)


BUYER = _token(1, ["BUYER"], BUYER_PERMS)
MERCHANT = _token(1001, ["MERCHANT"], MERCHANT_PERMS, merchant_id=1001)
SYSTEM = _token(999, ["SYSTEM"], SYSTEM_PERMS)


@pytest.fixture(scope="module")
def client():
    return TestClient(_make_app())


def test_auth03_buyer_scope_ok(client):
    assert _get(client, "/buyer/orders", BUYER).status_code == 200


def test_auth03_buyer_cannot_access_merchant_endpoint(client):
    """BUYER 访问商家订单接口 → 403（无 order:view_merchant）。"""
    r = _get(client, "/merchant/orders", BUYER)
    assert r.status_code == 403
    assert r.json()["code"] == errors.FORBIDDEN


def test_auth03_buyer_cannot_ship(client):
    """BUYER 发货 → 403（无 order:ship）。"""
    r = _get(client, "/ship", BUYER)
    assert r.status_code == 403


def test_auth03_buyer_cannot_audit_after_sale(client):
    """BUYER 审核售后 → 403（无 after_sale:audit）。"""
    r = _get(client, "/after-sale/audit", BUYER)
    assert r.status_code == 403


def test_auth03_merchant_cannot_confirm_receipt(client):
    """MERCHANT 确认收货 → 403（无 order:confirm_self）。"""
    r = _get(client, "/order/confirm", MERCHANT)
    assert r.status_code == 403


def test_auth03_merchant_cannot_call_payment_callback(client):
    """MERCHANT 调用支付回调 → 403（payment:callback 仅 SYSTEM）。"""
    r = _get(client, "/payment/callback", MERCHANT)
    assert r.status_code == 403


def test_auth03_buyer_can_view_own_payment(client):
    """BUYER 可查询自己的支付；MERCHANT 无 payment:view_self → 403。"""
    assert _get(client, "/payment/view_self", BUYER).status_code == 200
    assert _get(client, "/payment/view_self", MERCHANT).status_code == 403


def test_auth03_order_view_is_system_only(client):
    """内部订单查询 order:view 仅 SYSTEM 持有（BUYER/MERCHANT → 403）。"""
    for token in (BUYER, MERCHANT):
        r = _get(client, "/order/view", token)
        assert r.status_code == 403
    assert _get(client, "/order/view", SYSTEM).status_code == 200


def test_auth03_buyer_can_view_own_logistics(client):
    """BUYER 可查自己的物流（logistics:view_self）；MERCHANT 无物流权限 → 403。"""
    assert _get(client, "/logistics/view_self", BUYER).status_code == 200
    assert _get(client, "/logistics/view_self", MERCHANT).status_code == 403


def test_auth03_logistics_internal_is_system_only(client):
    """物流内部端点（创建/查询）logistics:create / logistics:view 仅 SYSTEM。"""
    for path in ("/logistics/create", "/logistics/view"):
        for token in (BUYER, MERCHANT):
            r = _get(client, path, token)
            assert r.status_code == 403, f"{path} 应拒绝 {token}"
        assert _get(client, path, SYSTEM).status_code == 200


def test_auth03_logistics_sync_is_system_only(client):
    """物流状态同步 logistics:sync 仅 SYSTEM（BUYER/MERCHANT → 403）。"""
    for token in (BUYER, MERCHANT):
        r = _get(client, "/logistics/sync", token)
        assert r.status_code == 403
    assert _get(client, "/logistics/sync", SYSTEM).status_code == 200


def test_auth03_normal_user_cannot_call_system_endpoint(client):
    """普通用户（BUYER/MERCHANT）调用 SYSTEM 接口 → 403（system:job 仅 SYSTEM）。"""
    for token in (BUYER, MERCHANT):
        r = _get(client, "/system/job", token)
        assert r.status_code == 403
    assert _get(client, "/system/job", SYSTEM).status_code == 200


def test_auth03_system_role_endpoints_ok(client):
    """SYSTEM 角色可访问系统接口。"""
    assert _get(client, "/system/job", SYSTEM).status_code == 200


def test_auth03_roles_param_narrows_endpoint(client):
    """require_permission(roles=...) 收窄：BUYER 即使持有权限也被角色拦截。"""
    buyer_with_perm = _token(2, ["BUYER"], BUYER_PERMS + [PERM.ORDER_VIEW_MERCHANT])
    sys_with_perm = _token(999, ["SYSTEM"], SYSTEM_PERMS + [PERM.ORDER_VIEW_MERCHANT])
    # /orders-sys-or-merchant 声明 roles=["MERCHANT","SYSTEM"]
    assert _get(client, "/orders-sys-or-merchant", buyer_with_perm).status_code == 403  # 角色不符
    assert _get(client, "/orders-sys-or-merchant", MERCHANT).status_code == 200
    assert _get(client, "/orders-sys-or-merchant", sys_with_perm).status_code == 200


def test_auth03_missing_token_rejected(client):
    r = _get(client, "/buyer/orders")
    assert r.status_code == 401
    assert r.json()["code"] == errors.UNAUTHORIZED

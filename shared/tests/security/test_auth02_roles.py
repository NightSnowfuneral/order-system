"""AUTH02 角色：BUYER / MERCHANT / SYSTEM 常量与数据库 seed 一致，token 携带角色。"""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from shared import errors
from shared.auth import USER_TOKEN, create_token, require_permission
from shared.exceptions import ForbiddenError, register_exception_handlers
from shared.security import PERM, ROLE_BUYER, ROLE_MERCHANT, ROLE_SYSTEM, ROLES

SECRET = "test-auth02-secret-0123456789abcdef"


def test_auth02_role_constants():
    """角色常量：与 database/init/02-seed-data.sql 的 3 角色一致。"""
    assert ROLE_BUYER == "BUYER"
    assert ROLE_MERCHANT == "MERCHANT"
    assert ROLE_SYSTEM == "SYSTEM"
    assert set(ROLES) == {"BUYER", "MERCHANT", "SYSTEM"}


def _user(uid: int, roles, permissions, merchant_id=None):
    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(permissions), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        SECRET,
    )


def _make_app():
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/orders")
    def orders(_: dict = Depends(require_permission(SECRET, PERM.ORDER_VIEW_SELF))):
        return {"ok": True}

    @app.get("/ship")
    def ship(_: dict = Depends(require_permission(SECRET, PERM.ORDER_SHIP))):
        return {"ok": True}

    @app.get("/buyer-only")
    def buyer_only(_: dict = Depends(require_permission(SECRET, PERM.ORDER_VIEW_SELF,
                                                         roles=[ROLE_BUYER]))):
        return {"ok": True}

    return app


def test_auth02_roles_in_token_roundtrip():
    """token 中角色往返一致（BUYER / MERCHANT / SYSTEM 三种身份）。"""
    for roles in (["BUYER"], ["MERCHANT"], ["SYSTEM"]):
        token = _user(1, roles, [PERM.ORDER_VIEW_SELF])
        client = TestClient(_make_app())
        r = client.get("/orders", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200, f"{roles} 持有 order:view 应可访问"


def test_auth02_role_not_in_token_rejected():
    """require_permission(roles=...) 角色收窄：token 角色不含 BUYER → 403。"""
    client = TestClient(_make_app())
    # 空角色 token（即使持有权限）也被角色门槛拒绝
    token = _user(1, [], [PERM.ORDER_VIEW_SELF])
    r = client.get("/buyer-only", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    assert r.json()["code"] == 40300
    # MERCHANT 角色 token 同样被 BUYER 门槛拒绝
    merchant = _user(1001, [ROLE_MERCHANT], [PERM.ORDER_VIEW_SELF], merchant_id=1001)
    r = client.get("/buyer-only", headers={"Authorization": f"Bearer {merchant}"})
    assert r.status_code == 403
    # BUYER 角色通过
    buyer = _user(1, [ROLE_BUYER], [PERM.ORDER_VIEW_SELF])
    assert client.get("/buyer-only", headers={"Authorization": f"Bearer {buyer}"}).status_code == 200


def test_auth02_permission_not_in_role_rejected():
    """BUYER 角色不持有 order:ship（发货是商家权限）→ 403。"""
    token = _user(1, ["BUYER"], [PERM.ORDER_VIEW_SELF])  # BUYER 装配中无 order:ship
    client = TestClient(_make_app())
    r = client.get("/ship", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    assert r.json()["code"] == 40300

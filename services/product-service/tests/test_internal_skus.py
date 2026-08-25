"""内部 SKU 快照接口测试（SYSTEM 专属，order-service 下单校验/快照来源）。

覆盖：SYSTEM 查询成功（字段完整）/ 不存在 404 / BUYER·MERCHANT 角色不符 403 /
      未上架商品状态如实返回（order-service 据此拒绝购买）。
"""
import uuid

from shared.auth import USER_TOKEN, create_token
from shared.security import PERM, ROLE_SYSTEM


def _system():
    """SYSTEM 身份（order-service 自签同构：product:view + 库存内部权限）。"""
    from app.main import settings

    return create_token(
        {"user_id": 999, "username": "system", "roles": [ROLE_SYSTEM],
         "permissions": [PERM.PRODUCT_VIEW, PERM.INVENTORY_RESERVE, PERM.INVENTORY_RELEASE],
         "token_type": USER_TOKEN},
        settings.jwt_secret,
    )


def _create_spu(client, headers, merchant1, *, price="99.00"):
    """创建 SPU+1 个 SKU（默认不上架），返回 (spu_id, sku_id)。"""
    body = {
        "spu_no": f"TESTSPU-{uuid.uuid4().hex[:12]}",
        "name": f"TESTSKU-内部快照-{uuid.uuid4().hex[:6]}",
        "category_id": 1,
        "skus": [{"name": "SKU-1", "price": price}],
    }
    r = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r.status_code == 200, r.text
    spu = r.json()["data"]
    return spu["id"], spu["skus"][0]["id"]


def test_internal_sku_snapshot_ok(client, headers, merchant1):
    """SYSTEM 查询：快照字段完整（名称/价格/状态/商家归属）。"""
    spu_id, sku_id = _create_spu(client, headers, merchant1)
    r = client.post(f"/api/v1/products/spu/{spu_id}/publish", headers=headers(merchant1))
    assert r.status_code == 200, r.text

    r = client.get(f"/api/v1/internal/skus/{sku_id}", headers=headers(_system()))
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["sku_id"] == sku_id
    assert data["sku_name"] == "SKU-1"
    assert data["sku_price"] == "99.00"          # 金额字符串序列化
    assert data["sku_status"] == "ON_SALE"
    assert data["spu_id"] == spu_id
    assert data["spu_status"] == "ON_SALE"
    assert data["merchant_id"] == 1001           # 商家归属（SPU 上取）


def test_internal_sku_off_sale_reported(client, headers, merchant1):
    """未上架商品的 SKU 状态如实返回 OFF_SALE（可购买性由 order-service 判定）。"""
    _, sku_id = _create_spu(client, headers, merchant1)  # 默认不上架
    r = client.get(f"/api/v1/internal/skus/{sku_id}", headers=headers(_system()))
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["sku_status"] == "OFF_SALE"
    assert data["spu_status"] == "OFF_SALE"


def test_internal_sku_not_found(client, headers, merchant1, test_db):
    """SKU 不存在 → 404（40400）。"""
    r = client.get("/api/v1/internal/skus/999999999", headers=headers(_system()))
    assert r.status_code == 404
    assert r.json()["code"] == 40400


def test_internal_sku_roles_narrowed(client, headers, merchant1, buyer):
    """BUYER / MERCHANT 即使持有 product:view 也因角色不符 → 403（内部接口不暴露）。"""
    _, sku_id = _create_spu(client, headers, merchant1)
    for token in (buyer, merchant1):
        r = client.get(f"/api/v1/internal/skus/{sku_id}", headers=headers(token))
        assert r.status_code == 403, r.text
        assert r.json()["code"] == 40300


def test_internal_sku_requires_auth(client):
    """无 token → 401。"""
    r = client.get("/api/v1/internal/skus/1")
    assert r.status_code == 401

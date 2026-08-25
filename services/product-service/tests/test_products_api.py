"""商品 API 集成测试（真实 MySQL：product_db）。

覆盖：商品 CRUD / 上下架状态机 / 分页查询 / 买家查询 / 商家数据隔离 / 越权。
"""
import uuid

from shared.security import PERM


def _spu_body(name, category_id=1, skus=None):
    # spu_no 显式传 TESTSPU- 前缀：conftest 的 cleanup_products 按此前缀清理
    return {
        "name": name,
        "category_id": category_id,
        "spu_no": f"TESTSPU-{uuid.uuid4().hex[:12]}",
        "skus": skus or [
            {"name": f"{name} 曜石黑", "sale_attrs": {"color": "曜石黑"}, "price": "99.00"},
            {"name": f"{name} 珍珠白", "sale_attrs": {"color": "珍珠白"}, "price": "129.00"},
        ],
    }


def _create(client, headers, token, name):
    r = client.post("/api/v1/products/spu", json=_spu_body(name), headers=headers(token))
    assert r.status_code == 200, r.text
    return r.json()["data"]


# ============================================================
# 商品 CRUD
# ============================================================
def test_create_spu_with_multiple_skus(client, headers, merchant1):
    """创建 SPU + 多 SKU + 销售属性；新建默认下架；金额字符串序列化。"""
    data = _create(client, headers, merchant1, "TESTSPU-耳机-01")
    assert data["status"] == "OFF_SALE"            # 领域规则：新建默认下架
    assert data["merchant_id"] == 1001             # merchant_id 强制取当前用户
    assert len(data["skus"]) == 2
    sku = data["skus"][0]
    assert sku["sale_attrs"] == {"color": "曜石黑"}
    assert sku["price"] == "99.00"                 # Decimal → 字符串（无精度丢失）
    assert sku["status"] == "OFF_SALE"

    # 详情验证（商家视角）
    r = client.get(f"/api/v1/products/{data['id']}", headers=headers(merchant1))
    assert r.status_code == 200
    assert len(r.json()["data"]["skus"]) == 2


def test_create_spu_validation(client, headers, merchant1):
    """Pydantic 校验：无 SKU / 价格非法 / 销售属性重复 / 分类不存在。"""
    # 无 SKU → 400
    body = _spu_body("TESTSPU-无SKU")
    body["skus"] = []
    r = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r.status_code == 400
    assert r.json()["code"] == 40001              # 参数校验错误码

    # 价格 ≤ 0 → 400
    body = _spu_body("TESTSPU-价格", skus=[{"name": "s", "price": "0.00"}])
    r = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r.status_code == 400

    # 销售属性重复 → 400
    body = _spu_body("TESTSPU-重复", skus=[
        {"name": "a", "sale_attrs": {"color": "红"}, "price": "1.00"},
        {"name": "b", "sale_attrs": {"color": "红"}, "price": "2.00"},
    ])
    r = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r.status_code == 400
    assert "销售属性重复" in r.json()["message"]

    # 分类不存在 → 404
    body = _spu_body("TESTSPU-分类", category_id=99999)
    r = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r.status_code == 404
    assert r.json()["code"] == 40400


def test_create_spu_duplicate_no_conflict(client, headers, merchant1):
    """业务编号唯一约束兜底：重复 spu_no → 409（不落脏数据）。"""
    body = _spu_body("TESTSPU-编号冲突", skus=[{"name": "s", "price": "1.00"}])
    body["spu_no"] = "TESTSPU-CONFLICT-01"
    r1 = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r1.status_code == 200
    r2 = client.post("/api/v1/products/spu", json=body, headers=headers(merchant1))
    assert r2.status_code == 409
    assert r2.json()["code"] == 40920              # 唯一约束冲突错误码


# ============================================================
# 商品上下架（状态机）
# ============================================================
def test_publish_unpublish_flow(client, headers, merchant1, buyer):
    """OFF_SALE → ON_SALE（买家可见）→ OFF_SALE（买家不可见）；重复操作 409。"""
    data = _create(client, headers, merchant1, "TESTSPU-上下架")

    # 买家看不到未上架商品
    r = client.get(f"/api/v1/products/{data['id']}", headers=headers(buyer))
    assert r.status_code == 404

    # 上架 → 买家可见，且 SKU 在售
    r = client.post(f"/api/v1/products/spu/{data['id']}/publish", headers=headers(merchant1))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "ON_SALE"

    r = client.get(f"/api/v1/products/{data['id']}", headers=headers(buyer))
    assert r.status_code == 200
    assert len(r.json()["data"]["skus"]) == 2

    # 重复上架 → 409
    r = client.post(f"/api/v1/products/spu/{data['id']}/publish", headers=headers(merchant1))
    assert r.status_code == 409
    assert r.json()["code"] == 40900

    # 下架 → 买家不可见；重复下架 409
    r = client.post(f"/api/v1/products/spu/{data['id']}/unpublish", headers=headers(merchant1))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "OFF_SALE"
    assert client.get(f"/api/v1/products/{data['id']}", headers=headers(buyer)).status_code == 404
    r = client.post(f"/api/v1/products/spu/{data['id']}/unpublish", headers=headers(merchant1))
    assert r.status_code == 409


# ============================================================
# 商品查询（分页 / 过滤）
# ============================================================
def test_query_pagination_and_filters(client, headers, merchant1):
    """分页 total/items；keyword / category / status 过滤（商家视角）。"""
    for i in range(3):
        _create(client, headers, merchant1, f"TESTSPU-查询-{i}")
    data = _create(client, headers, merchant1, "TESTSPU-查询-目标")

    # 分页（page_size=2）
    r = client.get("/api/v1/products", params={"page_size": 2, "page": 1}, headers=headers(merchant1))
    body = r.json()["data"]
    assert body["page"] == 1 and body["page_size"] == 2
    assert len(body["items"]) == 2
    assert body["total"] >= 4

    # keyword 过滤
    r = client.get("/api/v1/products", params={"keyword": "查询-目标"}, headers=headers(merchant1))
    body = r.json()["data"]
    assert body["total"] == 1
    assert body["items"][0]["id"] == data["id"]

    # category 过滤
    r = client.get("/api/v1/products", params={"category_id": 1}, headers=headers(merchant1))
    assert r.json()["data"]["total"] >= 4

    # status 过滤（商家管理视角）
    r = client.get("/api/v1/products", params={"status": "ON_SALE"}, headers=headers(merchant1))
    assert r.status_code == 200
    assert all(i["status"] == "ON_SALE" for i in r.json()["data"]["items"])


def test_buyer_query_only_on_sale(client, headers, merchant1, buyer):
    """买家查询：强制只返回允许购买的商品（ON_SALE），忽略传入状态参数。"""
    on_sale = _create(client, headers, merchant1, "TESTSPU-买家可见")
    off_sale = _create(client, headers, merchant1, "TESTSPU-买家不可见")
    client.post(f"/api/v1/products/spu/{on_sale['id']}/publish", headers=headers(merchant1))

    r = client.get("/api/v1/products", params={"status": "OFF_SALE"}, headers=headers(buyer))
    assert r.status_code == 200
    ids = [i["id"] for i in r.json()["data"]["items"]]
    assert on_sale["id"] in ids
    assert off_sale["id"] not in ids           # 买家传 OFF_SALE 也只会看到在售商品
    assert all(i["status"] == "ON_SALE" for i in r.json()["data"]["items"])


def test_categories_query(client, headers, merchant1, buyer):
    """分类查询：买家/商家均可；seed 分类（数码电子 ACTIVE）在列。"""
    for token in (merchant1, buyer):
        r = client.get("/api/v1/categories", headers=headers(token))
        assert r.status_code == 200
        names = [c["name"] for c in r.json()["data"]]
        assert "数码电子" in names


# ============================================================
# 数据隔离（MERCHANT 操作 / BUYER 查询）
# ============================================================
def test_merchant_data_isolation(client, headers, merchant1, merchant2, buyer):
    """商家 2 不能操作/查看商家 1 的商品；买家可跨商家购买在售商品。"""
    mine = _create(client, headers, merchant1, "TESTSPU-隔离A")

    # 商家 2 上架商家 1 的商品 → 403（无权操作非本商家商品）
    r = client.post(f"/api/v1/products/spu/{mine['id']}/publish", headers=headers(merchant2))
    assert r.status_code == 403
    assert r.json()["code"] == 40300

    # 商家 2 查看商家 1 的商品详情 → 403
    r = client.get(f"/api/v1/products/{mine['id']}", headers=headers(merchant2))
    assert r.status_code == 403

    # 商家 2 查询列表不含商家 1 的商品（merchant_id=1001 的商品不进 1002 的结果）
    client.post(f"/api/v1/products/spu/{mine['id']}/publish", headers=headers(merchant1))
    r = client.get("/api/v1/products", headers=headers(merchant2))
    ids = [i["id"] for i in r.json()["data"]["items"]]
    assert mine["id"] not in ids

    # 买家可跨商家购买在售商品（1001 的商品对买家可见）
    r = client.get(f"/api/v1/products/{mine['id']}", headers=headers(buyer))
    assert r.status_code == 200
    assert r.json()["data"]["merchant_id"] == 1001


def test_merchant_create_uses_own_merchant_id(client, headers, merchant2):
    """商家 2 创建商品 merchant_id 强制 = 自己（即使 payload 之外无法指定）。"""
    data = _create(client, headers, merchant2, "TESTSPU-隔离B")
    assert data["merchant_id"] == 1002


# ============================================================
# 越权（买家不能管理商品）
# ============================================================
def test_buyer_cannot_manage_products(client, headers, merchant1, buyer):
    """买家无 product:create / product:update → 创建/上下架均 403。"""
    r = client.post("/api/v1/products/spu", json=_spu_body("TESTSPU-买家创建"),
                    headers=headers(buyer))
    assert r.status_code == 403
    assert r.json()["code"] == 40300

    data = _create(client, headers, merchant1, "TESTSPU-买家上下架")
    for action in ("publish", "unpublish"):
        r = client.post(f"/api/v1/products/spu/{data['id']}/{action}", headers=headers(buyer))
        assert r.status_code == 403


def test_merchant_without_permission_rejected(client, headers, merchant1):
    """商家缺 product:create 权限 → 403（权限依赖兜底，即使角色是商家）。"""
    from shared.auth import USER_TOKEN, create_token
    from app.main import settings

    token = create_token(
        {"user_id": 1001, "username": "merchant001", "roles": ["MERCHANT"],
         "permissions": [], "merchant_id": 1001, "token_type": USER_TOKEN},
        settings.jwt_secret,
    )
    r = client.post("/api/v1/products/spu", json=_spu_body("TESTSPU-无权限"), headers=headers(token))
    assert r.status_code == 403
    assert r.json()["code"] == 40300

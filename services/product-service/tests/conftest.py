"""product-service 测试公共 fixtures（真实 MySQL：product_db）。

- token 签发与 API 使用同一 jwt_secret（app.api.products.settings.jwt_secret）
- get_db 依赖覆盖为测试 DBManager（连接池独立）
- 测试数据统一 TESTSPU-/TESTSKU- 前缀，模块结束时清理
"""
import os
import uuid

os.environ.setdefault("JWT_SECRET", "product-test-secret-0123456789abcdef")
# 与 app/infrastructure/db.py 的 get_settings("product-service").db_url 对应
# （pydantic-settings 按字段名 db_url 读环境变量 DB_URL）
os.environ.setdefault("DB_URL", "mysql+pymysql://root:root123@127.0.0.1:3307/product_db?charset=utf8mb4")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from shared.auth import USER_TOKEN, create_token  # noqa: E402
from shared.db import DBManager  # noqa: E402
from shared.security import PERM  # noqa: E402

TEST_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/product_db?charset=utf8mb4"


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture(scope="session")
def test_db():
    db = DBManager(TEST_DB_URL, pool_size=2, max_overflow=5)
    yield db
    db.dispose()


@pytest.fixture(scope="module")
def cleanup_products(test_db):
    """模块结束清理测试数据（spu_no/sku_no 前缀 TESTSPU/TESTSKU）。"""
    yield
    with test_db.engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM sku WHERE spu_id IN (SELECT id FROM spu "
            "WHERE spu_no LIKE 'TESTSPU-%' OR name LIKE 'TESTSPU-%')"
        ))
        conn.execute(text(
            "DELETE FROM spu WHERE spu_no LIKE 'TESTSPU-%' OR name LIKE 'TESTSPU-%'"
        ))


@pytest.fixture(scope="module")
def client(test_db, cleanup_products):
    """API 集成测试客户端（get_db 覆盖为测试库连接）。"""
    from app.api.deps import get_db
    from app.main import app

    app.dependency_overrides[get_db] = test_db.get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


# ---------------- token helpers ----------------
def _token(uid, roles, perms, merchant_id=None):
    from app.main import settings

    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(perms), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        settings.jwt_secret,
    )


@pytest.fixture(scope="module")
def merchant1():
    """商家 1001：拥有商品创建/上下架/查看权限。"""
    return _token(1001, ["MERCHANT"],
                  [PERM.PRODUCT_CREATE, PERM.PRODUCT_UPDATE, PERM.PRODUCT_VIEW],
                  merchant_id=1001)


@pytest.fixture(scope="module")
def merchant2():
    """商家 1002：另一商家（数据隔离目标）。"""
    return _token(1002, ["MERCHANT"],
                  [PERM.PRODUCT_CREATE, PERM.PRODUCT_UPDATE, PERM.PRODUCT_VIEW],
                  merchant_id=1002)


@pytest.fixture(scope="module")
def buyer():
    """买家 1：仅商品查看权限。"""
    return _token(1, ["BUYER"], [PERM.PRODUCT_VIEW])


@pytest.fixture(scope="module")
def headers():
    def _h(token):
        return {"Authorization": f"Bearer {token}"}
    return _h

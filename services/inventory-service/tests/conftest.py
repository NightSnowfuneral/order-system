"""inventory-service 测试公共 fixtures（真实 MySQL：inventory_db）。

- token 与 API 共用同一 jwt_secret（app.main.settings）
- get_db 依赖覆盖为测试 DBManager
- 测试库存行用独立 sku_id（900000+ 区间）自建，模块结束删除，不污染 seed 数据
"""
import os
import uuid

os.environ.setdefault("JWT_SECRET", "inventory-test-secret-0123456789abcdef")
# 与 app/infrastructure/db.py 的 get_settings("inventory-service").db_url 对应
os.environ.setdefault("DB_URL", "mysql+pymysql://root:root123@127.0.0.1:3307/inventory_db?charset=utf8mb4")
# 测试不启动 RabbitMQ 消费者线程（OrderShipped 消费由 test_consumer 直接调用验证）
os.environ.setdefault("ENABLE_CONSUMER", "false")
# 测试不启动 Outbox Relay 后台线程（C-8：InventoryReleased 发布由 test_outbox 直接验证）
os.environ.setdefault("ENABLE_RELAY", "false")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from shared.auth import USER_TOKEN, create_token  # noqa: E402
from shared.db import DBManager  # noqa: E402
from shared.security import PERM  # noqa: E402

TEST_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/inventory_db?charset=utf8mb4"


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture(scope="session")
def test_db():
    # 并发测试（F03 100 线程）需要足够连接池
    db = DBManager(TEST_DB_URL, pool_size=10, max_overflow=40)
    yield db
    db.dispose()


@pytest.fixture(scope="module")
def stock_factory(test_db):
    """测试库存行工厂：自建 sku_id 900000+ 的库存行，模块结束级联清理。"""
    created: list[int] = []

    def _mk(sku_id: int, merchant_id: int, available: int, sku_no: str | None = None) -> int:
        with test_db.engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO inventory "
                "(sku_id, sku_no, merchant_id, available, locked, sold, version, created_at, updated_at) "
                "VALUES (:s, :no, :m, :a, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP())"
            ), {"s": sku_id, "no": sku_no or f"TESTSKU-{sku_id}", "m": merchant_id, "a": available})
        created.append(sku_id)
        return sku_id

    yield _mk

    with test_db.engine.begin() as conn:
        for sku in created:
            conn.execute(text("DELETE FROM inventory_log WHERE sku_id = :s"), {"s": sku})
            conn.execute(text("DELETE FROM inventory_reservation WHERE sku_id = :s"), {"s": sku})
            conn.execute(text("DELETE FROM inventory WHERE sku_id = :s"), {"s": sku})


@pytest.fixture(scope="module")
def client(test_db):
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
    """商家 1001：库存查看 + 盘点调整权限。"""
    return _token(1001, ["MERCHANT"],
                  [PERM.INVENTORY_VIEW, PERM.INVENTORY_ADJUST], merchant_id=1001)


@pytest.fixture(scope="module")
def merchant2():
    """商家 1002：另一商家（数据隔离目标）。"""
    return _token(1002, ["MERCHANT"],
                  [PERM.INVENTORY_VIEW, PERM.INVENTORY_ADJUST], merchant_id=1002)


@pytest.fixture(scope="module")
def buyer():
    """买家 1：无任何库存权限（seed 装配不含库存权限）。"""
    return _token(1, ["BUYER"], [])


@pytest.fixture(scope="module")
def system():
    """SYSTEM：内部服务身份，仅 3 项库存内部权限。"""
    return _token(999, ["SYSTEM"],
                  [PERM.INVENTORY_RESERVE, PERM.INVENTORY_RELEASE, PERM.INVENTORY_CONFIRM])


@pytest.fixture(scope="module")
def headers():
    def _h(token):
        return {"Authorization": f"Bearer {token}"}
    return _h

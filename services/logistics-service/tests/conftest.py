"""logistics-service 测试公共 fixtures（真实 MySQL：logistics_db）。

- token 与 API 共用同一 jwt_secret（app.config.settings）
- get_db / get_service_client 依赖覆盖：测试库连接 + 假下游客户端
  （logistics-service 调 order-service 内部端点的 HTTP 由 FakeServiceClient 接管）
- 测试买家固定 user_id 900001/900002（seed 买家 1/2），下游假订单号由
  shipment_helper 统一生成并记录，模块结束按记录精确删除物流单（不做 LIKE 前缀清理）
"""
import os
import sys
from pathlib import Path

# 测试路径修正：保证可 import 本服务 app 包（无论从服务目录还是项目根运行 pytest）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("JWT_SECRET", "logistics-test-secret-0123456789abcdef")
os.environ.setdefault("DB_URL", "mysql+pymysql://root:root123@127.0.0.1:3307/logistics_db?charset=utf8mb4")
os.environ.setdefault("ORDER_SERVICE_URL", "http://fake-order:8003")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from shared.auth import USER_TOKEN, create_token  # noqa: E402
from shared.db import DBManager  # noqa: E402
from shared.security import PERM  # noqa: E402

TEST_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/logistics_db?charset=utf8mb4"
TEST_BUYERS = (900001, 900002)  # 测试买家区间（seed 买家为 1/2）
MERCHANT_ID = 1001

# ============================================================
# 假下游客户端（order-service 内部端点）
# ============================================================
class FakeServiceClient:
    """内存假客户端：可编程订单快照 + 调用记录（替代真实 HTTP）。"""

    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.downstream_down = False
        self.calls: dict[str, list] = {"get_order": []}

    def add_order(self, order_no, *, status="PENDING_SHIPMENT", user_id=900001,
                  total_amount="99.00", merchant_id=MERCHANT_ID) -> None:
        """登记一个订单（order 内部端点 GET /internal/orders/{order_no} 响应体）。"""
        self.orders[order_no] = {
            "order_no": order_no, "status": status, "user_id": user_id,
            "merchant_id": merchant_id, "total_amount": total_amount,
            "expire_at": "2026-08-21T05:00:00",
        }

    def get_order(self, order_no: str) -> dict:
        self.calls["get_order"].append(order_no)
        from app.infrastructure.service_client import DownstreamError
        if self.downstream_down:
            raise DownstreamError("order down")
        if order_no not in self.orders:
            raise DownstreamError("订单不存在", status_code=404, code=40400)
        return self.orders[order_no]


@pytest.fixture(scope="session")
def test_db():
    db = DBManager(TEST_DB_URL, pool_size=5, max_overflow=10)
    yield db
    db.dispose()


@pytest.fixture(scope="module")
def fake_client():
    """假下游客户端（模块级：调用记录跨用例可见）。"""
    return FakeServiceClient()


@pytest.fixture(autouse=True)
def _reset_fake_calls(fake_client):
    """每个测试用例独立：清空调用记录与可编程状态（防用例间污染）。"""
    fake_client.calls = {"get_order": []}
    fake_client.downstream_down = False
    yield


@pytest.fixture(scope="module")
def client(test_db, fake_client):
    """API 集成测试客户端（get_db + get_service_client 依赖覆盖）。"""
    from app.api.deps import get_db, get_service_client
    from app.main import app

    app.dependency_overrides[get_db] = test_db.get_db
    app.dependency_overrides[get_service_client] = lambda: fake_client
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(scope="module")
def created_orders():
    """本模块测试创建的订单号集合（cleanup 精确删除对应物流单）。"""
    return []


@pytest.fixture(scope="module", autouse=True)
def cleanup_shipments(test_db, created_orders):
    """模块结束清理测试物流单：按记录订单号精确删除（不做 LIKE 前缀清理）。"""
    yield
    if not created_orders:
        return
    with test_db.engine.begin() as conn:
        for order_no in created_orders:
            conn.execute(text("DELETE FROM logistics_shipments WHERE order_no = :o"),
                         {"o": order_no})


# ---------------- token helpers ----------------
def _token(uid, roles, perms, merchant_id=None):
    from app.config import get_settings

    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(perms), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        get_settings().jwt_secret,
    )


@pytest.fixture(scope="module")
def buyer():
    """测试买家 900001：查询自己的物流。"""
    return _token(900001, ["BUYER"], [PERM.LOGISTICS_VIEW_SELF])


@pytest.fixture(scope="module")
def buyer2():
    """测试买家 900002（数据隔离目标）。"""
    return _token(900002, ["BUYER"], [PERM.LOGISTICS_VIEW_SELF])


@pytest.fixture(scope="module")
def merchant():
    """商家 1001：无物流权限（查询 403）。"""
    return _token(1001, ["MERCHANT"], [PERM.ORDER_SHIP], merchant_id=MERCHANT_ID)


@pytest.fixture(scope="module")
def system():
    """SYSTEM：创建物流单 / 内部查询 / 状态同步（内部端点专属）。"""
    return _token(999, ["SYSTEM"], [PERM.LOGISTICS_CREATE, PERM.LOGISTICS_VIEW, PERM.LOGISTICS_SYNC])


@pytest.fixture(scope="module")
def headers():
    def _h(token):
        return {"Authorization": f"Bearer {token}"}
    return _h


@pytest.fixture(scope="module")
def shipment_helper(client, headers, fake_client, created_orders, system):
    """发货流程辅助：登记订单（假下游）→ 创建物流单 → 返回 (order_no, 响应 data)。

    注意：默认 token 必须通过 fixture 参数注入（闭包引用模块名 system 会拿到
    fixture 函数对象而非 token 字符串）。
    """
    seq = {"n": 0}

    def new_order(order_no=None, **kw) -> str:
        seq["n"] += 1
        if order_no is None:
            order_no = f"TLS{seq['n']:06d}"
        fake_client.add_order(order_no, **kw)
        created_orders.append(order_no)
        return order_no

    def create(order_no, token=None, carrier="顺丰速运", tracking_no="SF1234567890",
               merchant_id=MERCHANT_ID, **kw) -> dict:
        token = token or system
        body = {"order_no": order_no, "carrier": carrier, "tracking_no": tracking_no,
                "merchant_id": merchant_id}
        body.update(kw)
        r = client.post("/api/v1/internal/shipments", json=body, headers=headers(token))
        assert r.status_code == 200, r.text
        return r.json()["data"]

    return {"new_order": new_order, "create": create}

"""payment-service 测试公共 fixtures（真实 MySQL：payment_db）。

- token 与 API 共用同一 jwt_secret（app.config.settings）
- get_db / get_service_client 依赖覆盖：测试库连接 + 假下游客户端
  （payment-service 调 order-service 内部端点的 HTTP 由 FakeServiceClient 接管）
- 回调签名与业务共用 callback_sign_secret（conftest 注入固定值）
- 测试买家固定 user_id 900001/900002，模块结束按买家清理支付单/回调/Outbox，
  不污染 seed 支付单（PAY20260820000001，user 1）
"""
import os
import sys
import time
from pathlib import Path

# 测试路径修正：保证可 import 本服务 app 包（无论从服务目录还是项目根运行 pytest）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("JWT_SECRET", "payment-test-secret-0123456789abcdef")
os.environ.setdefault("DB_URL", "mysql+pymysql://root:root123@127.0.0.1:3307/payment_db?charset=utf8mb4")
os.environ.setdefault("ORDER_SERVICE_URL", "http://fake-order:8003")
os.environ.setdefault("CALLBACK_SIGN_SECRET", "test-callback-sign-secret")
os.environ.setdefault("ENABLE_RELAY", "false")  # 测试不启动 Outbox Relay 线程

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from shared.auth import USER_TOKEN, create_token  # noqa: E402
from shared.db import DBManager  # noqa: E402
from shared.security import PERM  # noqa: E402

from app.domain.signature import sign_callback  # noqa: E402

TEST_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/payment_db?charset=utf8mb4"
TEST_BUYERS = (900001, 900002)  # 测试买家区间（seed 买家为 1/2，seed 支付单 user 1）
SIGN_SECRET = "test-callback-sign-secret"

# ============================================================
# 假下游客户端（order-service 内部端点）
# ============================================================
class FakeServiceClient:
    """内存假客户端：可编程订单快照 + 调用记录（替代真实 HTTP）。"""

    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.downstream_down = False
        self.calls: dict[str, list] = {"get_order": []}

    def add_order(self, order_no, *, status="PENDING_PAYMENT", user_id=900001,
                  total_amount="99.00", merchant_id=1001) -> None:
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


@pytest.fixture(scope="module", autouse=True)
def cleanup_payments(test_db):
    """模块结束清理测试支付数据（按测试买家清理，不动 seed 支付单）。"""
    yield
    with test_db.engine.begin() as conn:
        for buyer_id in TEST_BUYERS:
            pnos = [r[0] for r in conn.execute(text(
                "SELECT payment_no FROM payments WHERE user_id = :uid"),
                {"uid": buyer_id}).fetchall()]
            if not pnos:
                continue
            for no in pnos:
                conn.execute(text("DELETE FROM payment_callbacks WHERE payment_no = :no"),
                             {"no": no})
                conn.execute(text("DELETE FROM outbox_events WHERE aggregate_id = :no"),
                             {"no": no})
            conn.execute(text("DELETE FROM payments WHERE user_id = :uid"), {"uid": buyer_id})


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
    """测试买家 900001：发起支付 + 查询自己的支付。"""
    return _token(900001, ["BUYER"], [PERM.PAYMENT_CREATE, PERM.PAYMENT_VIEW_SELF])


@pytest.fixture(scope="module")
def buyer2():
    """测试买家 900002（数据隔离目标）。"""
    return _token(900002, ["BUYER"], [PERM.PAYMENT_CREATE, PERM.PAYMENT_VIEW_SELF])


@pytest.fixture(scope="module")
def merchant():
    """商家 1001：无支付权限（回调/创建/查询均 403）。"""
    return _token(1001, ["MERCHANT"], [PERM.ORDER_SHIP], merchant_id=1001)


@pytest.fixture(scope="module")
def system():
    """SYSTEM：支付回调（内部端点专属）。"""
    return _token(999, ["SYSTEM"], [PERM.PAYMENT_CALLBACK])


@pytest.fixture(scope="module")
def headers():
    def _h(token):
        return {"Authorization": f"Bearer {token}"}
    return _h


@pytest.fixture(scope="module")
def cb():
    """回调签名工具：构造带合法签名的回调体。"""

    def make(payment_no, *, result="success", amount="99.00", trade_no=None,
             callback_id=None, timestamp=None, sign_override=None, **kw) -> dict:
        import uuid
        if trade_no is None:
            trade_no = f"TRADE-{uuid.uuid4().hex[:12]}"
        if callback_id is None:
            callback_id = f"CALLBACK-{uuid.uuid4().hex[:12]}"
        if timestamp is None:
            timestamp = int(time.time())
        body = {
            "callback_id": callback_id, "payment_no": payment_no,
            "trade_no": trade_no, "amount": amount, "result": result,
            "timestamp": timestamp,
        }
        canonical = "|".join((payment_no, trade_no, amount, result, str(timestamp)))
        body["sign"] = sign_override if sign_override is not None else sign_callback(
            SIGN_SECRET, canonical)
        body.update(kw)
        return body

    return make


@pytest.fixture(scope="module")
def payment_helper(client, headers, buyer, fake_client, cb):
    """支付流程辅助：登记订单 → 发起支付 → 返回 (payment_no, order_no)。"""
    seq = {"n": 0}

    def new_order(order_no=None, **kw) -> str:
        seq["n"] += 1
        if order_no is None:
            order_no = f"TESTORDER{seq['n']:06d}"
        fake_client.add_order(order_no, **kw)
        return order_no

    def create(order_no, buyer_token=buyer, amount="99.00", **kw) -> dict:
        body = {"order_no": order_no, "method": "wechat", "amount": amount}
        body.update(kw)
        r = client.post("/api/v1/payments", json=body, headers=headers(buyer_token))
        assert r.status_code == 200, r.text
        return r.json()["data"]

    return {"new_order": new_order, "create": create, "cb": cb}

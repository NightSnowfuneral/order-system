"""after-sale-service 测试公共 fixtures（真实 MySQL：after_sale_db）。

- token 与 API 共用同一 jwt_secret（app.config.settings）
- get_db / get_service_client 依赖覆盖：测试库连接 + 假下游客户端
  （order/payment 内部端点的 HTTP 由 FakeServiceClient 接管）
- 测试买家固定 user_id 900001/900002、商家 merchant_id 1001/1002，
  模块结束按买家/商家清理售后单/明细/日志/Outbox，不污染 seed 数据
"""
import os
import sys
from pathlib import Path

# 测试路径修正：保证可 import 本服务 app 包（无论从服务目录还是项目根运行 pytest）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("JWT_SECRET", "after-sale-test-secret-0123456789abcdef")
os.environ.setdefault("DB_URL", "mysql+pymysql://root:root123@127.0.0.1:3307/after_sale_db?charset=utf8mb4")
os.environ.setdefault("ORDER_SERVICE_URL", "http://fake-order:8003")
os.environ.setdefault("PAYMENT_SERVICE_URL", "http://fake-payment:8004")
os.environ.setdefault("ENABLE_RELAY", "false")      # 测试不启动 Outbox Relay 线程
os.environ.setdefault("ENABLE_SCHEDULER", "false")  # 测试不启动退款重试调度线程

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from shared.auth import USER_TOKEN, create_token  # noqa: E402
from shared.db import DBManager  # noqa: E402
from shared.security import PERM  # noqa: E402

TEST_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/after_sale_db?charset=utf8mb4"
TEST_BUYERS = (900001, 900002)          # 测试买家区间
TEST_MERCHANTS = (1001, 1002)           # 测试商家区间（seed 商家 1001，1002 为隔离目标）


def _item(order_item_no: str, sku_id: int, quantity: int, unit_price: str,
          sku_name: str = "测试商品") -> dict:
    return {
        "order_item_no": order_item_no, "sku_id": sku_id, "sku_name": sku_name,
        "quantity": quantity, "unit_price": unit_price,
        "total_price": f"{float(unit_price) * quantity:.2f}",
    }


# ============================================================
# 假下游客户端（order/payment 内部端点）
# ============================================================
class FakeServiceClient:
    """内存假客户端：可编程订单快照 + 退款结果 + 调用记录（替代真实 HTTP）。"""

    def __init__(self) -> None:
        self.orders: dict[str, dict] = {}
        self.refunds: dict[str, dict] = {}  # after_sale_no → 退款记录（模拟支付侧幂等）
        self.downstream_down = False        # 模拟下游不可用
        self.refund_fail_status: int | None = None  # 模拟退款被支付侧拒绝（409 等）
        self.calls: dict[str, list] = {"get_order": [], "enter_refunding": [],
                                       "refund_payment": []}

    def add_order(self, order_no, *, status="PENDING_SHIPMENT", user_id=900001,
                  merchant_id=1001, total_amount="99.00", items=None) -> None:
        """登记一个订单（order 内部端点 GET /internal/orders/{order_no} 响应体）。"""
        self.orders[order_no] = {
            "order_no": order_no, "status": status, "user_id": user_id,
            "merchant_id": merchant_id, "total_amount": total_amount,
            "expire_at": "2026-08-21T05:00:00",
            "items": items or [_item(f"{order_no}-ITM1", 910001, 1, "99.00")],
        }

    # ---------------- order 内部端点 ----------------
    def get_order(self, order_no: str) -> dict:
        from app.infrastructure.service_client import DownstreamError
        self.calls["get_order"].append(order_no)
        if self.downstream_down:
            raise DownstreamError("order down")
        if order_no not in self.orders:
            raise DownstreamError("订单不存在", status_code=404, code=40400)
        return self.orders[order_no]

    def enter_refunding(self, order_no: str, after_sale_no: str, sale_type: str) -> dict:
        from app.infrastructure.service_client import DownstreamError
        self.calls["enter_refunding"].append((order_no, after_sale_no))
        if self.downstream_down:
            raise DownstreamError("order down")
        return {"order_no": order_no, "status": "REFUNDING"}

    # ---------------- payment 内部端点 ----------------
    def refund_payment(self, order_no: str, after_sale_no: str, amount) -> dict:
        from app.infrastructure.service_client import DownstreamError
        self.calls["refund_payment"].append((order_no, after_sale_no))
        if self.downstream_down:
            raise DownstreamError("payment down")
        if self.refund_fail_status is not None:
            raise DownstreamError("退款被拒绝", status_code=self.refund_fail_status)
        # 幂等：同一 after_sale_no 返回同一笔退款记录（模拟支付侧 UK）
        if after_sale_no not in self.refunds:
            self.refunds[after_sale_no] = {
                "payment_no": f"PAYTEST-{len(self.refunds) + 1:06d}",
                "order_no": order_no, "after_sale_no": after_sale_no,
                "amount": str(amount), "status": "SUCCESS",
                "refunded_at": "2026-08-21T07:00:00",
            }
        return self.refunds[after_sale_no]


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
def _reset_fake(fake_client):
    """每个测试用例独立：清空调用记录与可编程状态（防用例间污染）。"""
    fake_client.calls = {"get_order": [], "enter_refunding": [], "refund_payment": []}
    fake_client.refunds = {}  # 支付侧幂等记录（每用例独立）
    fake_client.downstream_down = False
    fake_client.refund_fail_status = None
    yield


@pytest.fixture(autouse=True)
def _clean_outbox(test_db):
    """每用例结束清空售后 outbox 事件：事件断言只针对当次用例写入。"""
    yield
    with test_db.engine.begin() as conn:
        conn.execute(text("DELETE FROM outbox_events WHERE aggregate_type = 'after_sale'"))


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
def cleanup_after_sales(test_db):
    """模块结束清理测试售后数据（按测试买家/商家清理，不动 seed 数据）。

    注意：text() 绑定参数不展开 tuple，IN 条件必须逐值拼接（用可展开的
    bindparam(expanding=True) 或逐 id 循环）。
    """
    yield
    # 注意：text() 绑定参数不展开 tuple/list，IN 条件必须按值显式拼占位符
    # （SQLAlchemy 1.4 的 text() 不支持 bindparams= 关键字，bindparam(expanding=True) 仅限
    # 核心 select 构造，此处直接为每个值生成 :u0/:u1/:m0/:m1 占位符，版本无关）
    uids, mids = list(TEST_BUYERS), list(TEST_MERCHANTS)
    uid_ph = ", ".join(f":u{i}" for i in range(len(uids)))
    mid_ph = ", ".join(f":m{i}" for i in range(len(mids)))
    params = {f"u{i}": v for i, v in enumerate(uids)}
    params.update({f"m{i}": v for i, v in enumerate(mids)})
    with test_db.engine.begin() as conn:
        ids = [r[0] for r in conn.execute(
            text(f"SELECT id FROM after_sales WHERE user_id IN ({uid_ph})"
                 f" OR merchant_id IN ({mid_ph})"), params).fetchall()]
        for sid in ids:
            conn.execute(text("DELETE FROM after_sale_items WHERE after_sale_id = :id"),
                         {"id": sid})
            conn.execute(text("DELETE FROM after_sale_logs WHERE after_sale_id = :id"),
                         {"id": sid})
        conn.execute(text("DELETE FROM outbox_events WHERE aggregate_type = 'after_sale'"))
        conn.execute(
            text(f"DELETE FROM after_sales WHERE user_id IN ({uid_ph})"
                 f" OR merchant_id IN ({mid_ph})"), params)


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
    """测试买家 900001：申请售后 + 查看自己的售后 + 填写退货物流。"""
    return _token(900001, ["BUYER"],
                  [PERM.AFTER_SALE_CREATE, PERM.AFTER_SALE_VIEW_SELF,
                   PERM.AFTER_SALE_RETURN_SHIP])


@pytest.fixture(scope="module")
def buyer2():
    """测试买家 900002（数据隔离目标）。"""
    return _token(900002, ["BUYER"],
                  [PERM.AFTER_SALE_CREATE, PERM.AFTER_SALE_VIEW_SELF,
                   PERM.AFTER_SALE_RETURN_SHIP])


@pytest.fixture(scope="module")
def merchant():
    """商家 1001：审核售后 + 确认收货。"""
    return _token(1001, ["MERCHANT"],
                  [PERM.AFTER_SALE_AUDIT, PERM.AFTER_SALE_RECEIVE], merchant_id=1001)


@pytest.fixture(scope="module")
def merchant2():
    """商家 1002：另一商家（数据隔离目标）。"""
    return _token(1002, ["MERCHANT"],
                  [PERM.AFTER_SALE_AUDIT, PERM.AFTER_SALE_RECEIVE], merchant_id=1002)


@pytest.fixture(scope="module")
def system():
    """SYSTEM：手动触发退款重试（内部端点专属）。"""
    return _token(999, ["SYSTEM"], [PERM.PAYMENT_REFUND])


@pytest.fixture(scope="module")
def headers():
    def _h(token):
        return {"Authorization": f"Bearer {token}"}
    return _h

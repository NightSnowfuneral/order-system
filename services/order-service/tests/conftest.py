"""order-service 测试公共 fixtures（真实 MySQL：order_db）。

- token 与 API 共用同一 jwt_secret（app.config.settings）
- get_db / get_service_client 依赖覆盖：测试库连接 + 假下游客户端
  （order-service 的跨服务 HTTP 调用全部由 FakeServiceClient 接管，确定性测试）
- 测试买家固定 user_id 900001/900002，模块结束按买家清理订单/明细/日志/Outbox，
  不污染 seed 订单（SO20260820000001，user 1 / merchant 1001）
"""
import os
import uuid

os.environ.setdefault("JWT_SECRET", "order-test-secret-0123456789abcdef")
# pydantic-settings 按字段名读环境变量：db_url → DB_URL（见 shared/config.py）
os.environ.setdefault("DB_URL", "mysql+pymysql://root:root123@127.0.0.1:3307/order_db?charset=utf8mb4")
# 假客户端接管跨服务调用，真实 URL 不会被请求
os.environ.setdefault("PRODUCT_SERVICE_URL", "http://fake-product:8001")
os.environ.setdefault("INVENTORY_SERVICE_URL", "http://fake-inventory:8002")
# 测试环境不启动 RabbitMQ 消费者线程（支付事件消费由 test_payment_event 直接调用验证）
os.environ.setdefault("ENABLE_CONSUMER", "false")
# 测试环境不启动 Outbox Relay 线程（OrderShipped 投递由 outbox 单元测试直接验证）
os.environ.setdefault("ENABLE_RELAY", "false")
# 测试环境不启动定时任务调度线程（F08 任务由 test_job_worker 直接调用验证）
os.environ.setdefault("ENABLE_SCHEDULER", "false")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from shared.auth import USER_TOKEN, create_token  # noqa: E402
from shared.db import DBManager  # noqa: E402
from shared.security import PERM  # noqa: E402

TEST_DB_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/order_db?charset=utf8mb4"
TEST_BUYERS = (900001, 900002)  # 测试买家区间（seed 买家为 1/2，避免冲突）

# ============================================================
# 假下游客户端（product / inventory 内部端点）
# ============================================================
class FakeServiceClient:
    """内存假客户端：可编程 SKU 快照/库存结果/物流单 + 调用记录（替代真实 HTTP）。"""

    def __init__(self) -> None:
        self.skus: dict[int, dict] = {}
        self.stock_short_skus: set[int] = set()   # occupy 返回 40910 的 SKU
        self.shipments: dict[str, dict] = {}       # order_no → 物流单（模拟 logistics）
        self.shipments_down = False                # logistics 不可用（503）
        self.downstream_down = False               # 下游整体不可用（503）
        self.release_down = False                  # 库存释放不可用（503，测补偿重试）
        self.calls: dict[str, list] = {
            "get_sku": [], "occupy": [], "release": [], "create_shipment": [],
            "get_shipment": [],
        }

    def add_sku(self, sku_id, *, name=None, price="99.00", sku_status="ON_SALE",
                spu_status="ON_SALE", merchant_id=1001, spu_id=1, spu_name="测试商品") -> None:
        """登记一个可购买的 SKU（product-service 内部端点响应体）。"""
        self.skus[sku_id] = {
            "sku_id": sku_id, "sku_no": f"TESTSKU-{sku_id}",
            "sku_name": name or f"测试SKU-{sku_id}", "sku_price": price,
            "sku_status": sku_status, "spu_id": spu_id, "spu_name": spu_name,
            "spu_status": spu_status, "merchant_id": merchant_id,
        }

    # ---- 下游方法（与 ServiceClient 同签名）----
    def get_sku(self, sku_id: int) -> dict:
        self.calls["get_sku"].append(sku_id)
        if sku_id not in self.skus:
            from app.infrastructure.service_client import DownstreamError
            raise DownstreamError("SKU 不存在", status_code=404, code=40400)
        return self.skus[sku_id]

    def occupy(self, sku_id: int, order_no: str, quantity: int) -> dict:
        self.calls["occupy"].append((sku_id, order_no, quantity))
        from app.infrastructure.service_client import DownstreamError
        if self.downstream_down:
            raise DownstreamError("inventory down")
        if sku_id not in self.skus:
            raise DownstreamError("SKU 不存在", status_code=404, code=40400)
        if sku_id in self.stock_short_skus:
            raise DownstreamError("库存不足", status_code=409, code=40910)
        return {"order_no": order_no, "sku_id": sku_id, "quantity": quantity,
                "status": "RESERVED", "available": 97, "locked": 3, "sold": 0}

    def release(self, sku_id: int, order_no: str, quantity: int) -> dict:
        self.calls["release"].append((sku_id, order_no, quantity))
        from app.infrastructure.service_client import DownstreamError
        if self.release_down or self.downstream_down:
            raise DownstreamError("inventory release down")
        if sku_id not in self.skus:
            raise DownstreamError("预占记录不存在", status_code=404, code=40400)
        return {"order_no": order_no, "sku_id": sku_id, "quantity": quantity,
                "status": "RELEASED", "available": 100, "locked": 0, "sold": 0}

    # ---- logistics（需求 5.5：发货创建物流单 / 详情聚合物流）----
    def create_shipment(self, order_no: str, carrier: str, tracking_no: str,
                        merchant_id: int) -> dict:
        self.calls["create_shipment"].append((order_no, carrier, tracking_no, merchant_id))
        from app.infrastructure.service_client import DownstreamError
        if self.shipments_down or self.downstream_down:
            raise DownstreamError("logistics down")
        if order_no in self.shipments:  # 幂等：重复发货返回已有物流单
            return self.shipments[order_no]
        import uuid
        shipment = {
            "shipment_no": f"LS{uuid.uuid4().hex[:8].upper()}",
            "order_no": order_no, "company": carrier, "tracking_no": tracking_no,
            "status": "SHIPPED", "shipped_at": "2026-08-21T06:00:00",
            "processed": True,
        }
        self.shipments[order_no] = shipment
        return shipment

    def get_shipment(self, order_no: str) -> dict | None:
        self.calls["get_shipment"].append(order_no)
        from app.infrastructure.service_client import DownstreamError
        if self.shipments_down or self.downstream_down:
            raise DownstreamError("logistics down")
        return self.shipments.get(order_no)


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
    """每个测试用例独立：清空下游调用记录与可编程状态（防用例间污染）。"""
    fake_client.calls = {"get_sku": [], "occupy": [], "release": [],
                         "create_shipment": [], "get_shipment": []}
    fake_client.stock_short_skus = set()
    fake_client.shipments = {}
    fake_client.shipments_down = False
    fake_client.downstream_down = False
    fake_client.release_down = False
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
def cleanup_orders(test_db):
    """模块结束清理测试订单（按测试买家清理全部关联数据）。"""
    yield
    with test_db.engine.begin() as conn:
        for buyer_id in TEST_BUYERS:
            nos = [r[0] for r in conn.execute(text(
                "SELECT order_no FROM orders WHERE user_id = :uid"), {"uid": buyer_id}).fetchall()]
            if not nos:
                continue
            conn.execute(text(
                "DELETE FROM order_status_logs WHERE order_id IN "
                "(SELECT id FROM orders WHERE user_id = :uid)"), {"uid": buyer_id})
            conn.execute(text(
                "DELETE FROM order_items WHERE order_id IN "
                "(SELECT id FROM orders WHERE user_id = :uid)"), {"uid": buyer_id})
            for no in nos:
                conn.execute(text("DELETE FROM outbox_events WHERE aggregate_id = :no"),
                             {"no": no})
            conn.execute(text("DELETE FROM orders WHERE user_id = :uid"), {"uid": buyer_id})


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
    """测试买家 900001（BUYER 全部订单权限，与 seed 买家 1 隔离）。"""
    return _token(900001, ["BUYER"],
                  [PERM.ORDER_CREATE, PERM.ORDER_VIEW_SELF, PERM.ORDER_CANCEL_SELF,
                   PERM.ORDER_CONFIRM_SELF])


@pytest.fixture(scope="module")
def buyer2():
    """测试买家 900002（数据隔离目标）。"""
    return _token(900002, ["BUYER"],
                  [PERM.ORDER_CREATE, PERM.ORDER_VIEW_SELF, PERM.ORDER_CANCEL_SELF,
                   PERM.ORDER_CONFIRM_SELF])


@pytest.fixture(scope="module")
def merchant1():
    """商家 1001：订单查看 + 发货。"""
    return _token(1001, ["MERCHANT"], [PERM.ORDER_VIEW_MERCHANT, PERM.ORDER_SHIP],
                  merchant_id=1001)


@pytest.fixture(scope="module")
def merchant2():
    """商家 1002：数据隔离目标。"""
    return _token(1002, ["MERCHANT"], [PERM.ORDER_VIEW_MERCHANT, PERM.ORDER_SHIP],
                  merchant_id=1002)


@pytest.fixture(scope="module")
def system():
    """SYSTEM：超时取消 / 自动确认 / 服务间只读查询（内部端点专属权限）。"""
    return _token(999, ["SYSTEM"],
                  [PERM.ORDER_CANCEL, PERM.ORDER_CONFIRM, PERM.ORDER_VIEW])


@pytest.fixture(scope="module")
def headers():
    def _h(token):
        return {"Authorization": f"Bearer {token}"}
    return _h


@pytest.fixture(scope="module")
def order_helper(client, headers, buyer, fake_client, test_db):
    """订单流程辅助：建 SKU → 下单 → 任意改前置状态（绕过支付回调）。"""
    sku_seq = {"n": 0}

    def new_sku(**kw) -> int:
        sku_seq["n"] += 1
        sku_id = 910000 + sku_seq["n"]
        fake_client.add_sku(sku_id, **kw)
        return sku_id

    def create(buyer_token=buyer, items=None, rid=None, **kw) -> dict:
        """创建订单返回响应 JSON（data）。"""
        if items is None:
            items = [{"sku_id": new_sku(), "quantity": 1}]
        if rid is None:
            rid = f"TESTCR-{uuid.uuid4().hex[:16]}"
        body = {
            "client_request_id": rid,
            "items": items,
            "receiver_name": "测试收货人",
            "receiver_phone": "13800000000",
            "receiver_address": "测试地址 1 号",
        }
        body.update(kw)
        r = client.post("/api/v1/orders", json=body, headers=headers(buyer_token))
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def set_status(order_no: str, status: str) -> None:
        """直改 DB 前置状态（模拟支付回调等外部状态推进，被测迁移仍走状态机）。"""
        with test_db.engine.begin() as conn:
            conn.execute(text("UPDATE orders SET status = :s WHERE order_no = :no"),
                         {"s": status, "no": order_no})

    return {"new_sku": new_sku, "create": create, "set_status": set_status}

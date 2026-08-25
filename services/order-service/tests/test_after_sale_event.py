"""F09 售后事件测试（C-7 售后阶段）：订单迁移 REFUNDING + 退款完成事件关闭订单。

- enter_refunding：合法来源（PENDING_SHIPMENT / SHIPPED / COMPLETED）→ REFUNDING，
  状态日志 operator=SYSTEM、remark 记录 after_sale_no/type；
  幂等（已 REFUNDING 直接返回，不重复写日志）；非法前置（CLOSED / PENDING_PAYMENT 等）
  → 状态机拒绝（409 冲突）
- close_refunded：消费 after_sale.refunded（MQ payload）→ REFUNDING → CLOSED（终态）；
  幂等（已 CLOSED 直接返回）；非 REFUNDING 收到关闭事件 → ConflictError（MQ 重试 → DLQ 留痕）
- 内部 API POST /api/v1/internal/orders/{order_no}/refunding：
  仅 SYSTEM + order:refund 权限；BUYER / MERCHANT / 无权限 SYSTEM → 403
"""
import pytest
from sqlalchemy import text

from app.application.order_service import OrderService
from app.infrastructure.service_client import ServiceClient
from shared import errors
from shared.exceptions import ConflictError, NotFoundError
from shared.security import PERM

AFTER_SALE_NO = "AS20260821000001"
REFUND_ONLY = "REFUND_ONLY"
REFUND_BODY = {"after_sale_no": AFTER_SALE_NO, "type": REFUND_ONLY}


def _db_rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _service(test_db):
    """真实 OrderService（挂真实 DB session；事件消费不调下游，client 用假地址）。"""
    session = test_db.session_factory()
    return OrderService(session, ServiceClient("http://fake:1", "http://fake:2",
                                               "http://fake:5", "x")), session


def _system_user():
    """服务层 SYSTEM 身份（enter_refunding 不依赖具体字段，仅标记身份）。"""
    return {"user_id": 999, "username": "u999", "roles": ["SYSTEM"],
            "permissions": [PERM.ORDER_REFUND]}


def _system_token(perms, *, roles=("SYSTEM",)):
    """构造内部端点令牌（与 conftest._token 同构：测试库与 API 共用同一 jwt_secret）。"""
    from app.config import get_settings
    from shared.auth import USER_TOKEN, create_token

    return create_token(
        {"user_id": 999, "username": "u999", "roles": list(roles),
         "permissions": list(perms), "merchant_id": None,
         "token_type": USER_TOKEN},
        get_settings().jwt_secret,
    )


def _status(test_db, order_no):
    return _db_rows(test_db, "SELECT status FROM orders WHERE order_no = :no",
                    no=order_no)[0][0]


def _logs(test_db, order_no):
    return _db_rows(test_db,
                    "SELECT from_status, to_status, operator, remark FROM order_status_logs "
                    "WHERE order_id = (SELECT id FROM orders WHERE order_no = :no) ORDER BY id",
                    no=order_no)


# ============================================================
# enter_refunding：合法来源 → REFUNDING（服务层）
# ============================================================
def test_enter_refunding_pending_shipment(client, headers, buyer, order_helper, test_db):
    """售后进入退款：PENDING_SHIPMENT（仅退款）→ REFUNDING，
    日志 operator=SYSTEM 且备注含售后单号与售后类型。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")

    service, session = _service(test_db)
    try:
        out = service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
    finally:
        session.close()
    assert out.status == "REFUNDING"
    assert _status(test_db, order_no) == "REFUNDING"

    last = _logs(test_db, order_no)[-1]
    assert last[0] == "PENDING_SHIPMENT" and last[1] == "REFUNDING"
    assert last[2] == "SYSTEM"
    assert AFTER_SALE_NO in last[3] and REFUND_ONLY in last[3]


@pytest.mark.parametrize("from_status", ["SHIPPED", "COMPLETED"])
def test_enter_refunding_shipped_completed(client, headers, buyer, order_helper, test_db,
                                           from_status):
    """售后进入退款：SHIPPED / COMPLETED（退货退款）→ REFUNDING 均合法。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, from_status)

    service, session = _service(test_db)
    try:
        out = service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, "RETURN_REFUND")
    finally:
        session.close()
    assert out.status == "REFUNDING"
    assert _status(test_db, order_no) == "REFUNDING"
    assert _logs(test_db, order_no)[-1][0] == from_status


def test_enter_refunding_idempotent(client, headers, buyer, order_helper, test_db):
    """重复进入退款（重复审核/重复确认收货）：已 REFUNDING → 幂等返回，不重复写日志。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")

    service, session = _service(test_db)
    try:
        out1 = service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
        out2 = service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
    finally:
        session.close()
    assert out1.status == out2.status == "REFUNDING"
    # 初始日志 + 一次 REFUNDING 迁移（重复调用不新增日志）
    refunding_logs = [l for l in _logs(test_db, order_no) if l[1] == "REFUNDING"]
    assert len(refunding_logs) == 1


@pytest.mark.parametrize("status", ["CLOSED", "PENDING_PAYMENT", "CANCELLED"])
def test_enter_refunding_illegal_state(client, headers, buyer, order_helper, test_db, status):
    """非法前置：CLOSED（终态）/ PENDING_PAYMENT（未支付）/ CANCELLED（已取消）
    → 状态机拒绝（409），订单状态不变。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, status)

    service, session = _service(test_db)
    try:
        with pytest.raises(ConflictError):
            service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
    finally:
        session.close()
    assert _status(test_db, order_no) == status


def test_enter_refunding_order_not_found(test_db):
    """订单不存在 → NotFoundError。"""
    service, session = _service(test_db)
    try:
        with pytest.raises(NotFoundError):
            service.enter_refunding(_system_user(), "NO-SUCH-ORDER", AFTER_SALE_NO, REFUND_ONLY)
    finally:
        session.close()


# ============================================================
# close_refunded：消费 after_sale.refunded（REFUNDING → CLOSED）
# ============================================================
def test_close_refunded_closes_order(client, headers, buyer, order_helper, test_db):
    """消费退款完成事件：REFUNDING → CLOSED（终态），日志 operator=SYSTEM 备注含售后单号。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")

    service, session = _service(test_db)
    try:
        service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
        out = service.close_refunded({"order_no": order_no, "after_sale_no": AFTER_SALE_NO})
    finally:
        session.close()
    assert out.status == "CLOSED"
    assert _status(test_db, order_no) == "CLOSED"

    last = _logs(test_db, order_no)[-1]
    assert last[0] == "REFUNDING" and last[1] == "CLOSED"
    assert last[2] == "SYSTEM" and AFTER_SALE_NO in last[3]


def test_close_refunded_idempotent(client, headers, buyer, order_helper, test_db):
    """重复关闭事件（MQ 重试/退款后重复通知）：已 CLOSED → 幂等直接返回，不重复写日志。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")

    service, session = _service(test_db)
    try:
        service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
        service.close_refunded({"order_no": order_no, "after_sale_no": AFTER_SALE_NO})
        out2 = service.close_refunded({"order_no": order_no, "after_sale_no": AFTER_SALE_NO})
    finally:
        session.close()
    assert out2.status == "CLOSED"
    closed_logs = [l for l in _logs(test_db, order_no) if l[1] == "CLOSED"]
    assert len(closed_logs) == 1


def test_close_refunded_wrong_status_conflict(client, headers, buyer, order_helper, test_db):
    """非 REFUNDING 收到退款完成事件（PENDING_SHIPMENT 直接收关闭事件）
    → ConflictError（MQ 重试 → DLQ 留痕），订单状态不变。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")  # 从未进入 REFUNDING

    service, session = _service(test_db)
    try:
        with pytest.raises(ConflictError):
            service.close_refunded({"order_no": order_no, "after_sale_no": AFTER_SALE_NO})
    finally:
        session.close()
    assert _status(test_db, order_no) == "PENDING_SHIPMENT"


def test_close_refunded_order_not_found(test_db):
    """订单不存在 → NotFoundError。"""
    service, session = _service(test_db)
    try:
        with pytest.raises(NotFoundError):
            service.close_refunded({"order_no": "NO-SUCH-ORDER", "after_sale_no": AFTER_SALE_NO})
    finally:
        session.close()


def test_consumer_handler_after_sale_refunded(client, headers, buyer, order_helper, test_db):
    """消费者入口 _on_after_sale_refunded：消息壳 {payload} 解包 → REFUNDING → CLOSED。"""
    from app.main import _on_after_sale_refunded

    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")

    service, session = _service(test_db)
    try:
        service.enter_refunding(_system_user(), order_no, AFTER_SALE_NO, REFUND_ONLY)
    finally:
        session.close()

    _on_after_sale_refunded({"payload": {"order_no": order_no, "after_sale_no": AFTER_SALE_NO}})
    assert _status(test_db, order_no) == "CLOSED"


# ============================================================
# 内部 API POST /{order_no}/refunding（SYSTEM + order:refund）
# ============================================================
def test_refunding_api_success(client, headers, order_helper, test_db):
    """SYSTEM（order:refund）调 /refunding：PENDING_SHIPMENT → REFUNDING，
    日志 operator=SYSTEM 备注含售后单号。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "PENDING_SHIPMENT")
    token = _system_token([PERM.ORDER_REFUND])

    r = client.post(f"/api/v1/internal/orders/{order_no}/refunding",
                    json=REFUND_BODY, headers=headers(token))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "REFUNDING"
    assert _status(test_db, order_no) == "REFUNDING"
    last = _logs(test_db, order_no)[-1]
    assert last[1] == "REFUNDING" and last[2] == "SYSTEM" and AFTER_SALE_NO in last[3]


def test_refunding_api_idempotent(client, headers, order_helper, test_db):
    """重复调用 /refunding（API 幂等）：两次 200，状态仍 REFUNDING，REFUNDING 迁移日志仅一条。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "SHIPPED")
    token = _system_token([PERM.ORDER_REFUND])

    for _ in range(2):
        r = client.post(f"/api/v1/internal/orders/{order_no}/refunding",
                        json=REFUND_BODY, headers=headers(token))
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "REFUNDING"
    assert len([l for l in _logs(test_db, order_no) if l[1] == "REFUNDING"]) == 1


@pytest.mark.parametrize("status", ["CLOSED", "PENDING_PAYMENT"])
def test_refunding_api_illegal_state(client, headers, order_helper, test_db, status):
    """非法前置经 API：CLOSED（终态）/ PENDING_PAYMENT（状态机拒绝）→ 409（40900），状态不变。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, status)
    token = _system_token([PERM.ORDER_REFUND])

    r = client.post(f"/api/v1/internal/orders/{order_no}/refunding",
                    json=REFUND_BODY, headers=headers(token))
    assert r.status_code == 409 and r.json()["code"] == 40900
    assert _status(test_db, order_no) == status


def test_refunding_api_forbidden(client, headers, buyer, merchant1, system, order_helper):
    """越权：BUYER / MERCHANT → 403；SYSTEM 但无 order:refund 权限 → 403；
    BUYER 角色即使持有 order:refund → 403（roles=[SYSTEM] 收窄）。"""
    data = order_helper["create"]()
    order_no = data["order_no"]

    for token in (buyer, merchant1, system):
        r = client.post(f"/api/v1/internal/orders/{order_no}/refunding",
                        json=REFUND_BODY, headers=headers(token))
        assert r.status_code == 403 and r.json()["code"] == 40300

    buyer_perm_token = _system_token([PERM.ORDER_REFUND], roles=("BUYER",))
    r = client.post(f"/api/v1/internal/orders/{order_no}/refunding",
                    json=REFUND_BODY, headers=headers(buyer_perm_token))
    assert r.status_code == 403 and r.json()["code"] == 40300


def test_refunding_api_missing_token(client, order_helper):
    """无 token → 401。"""
    data = order_helper["create"]()
    r = client.post(f"/api/v1/internal/orders/{data['order_no']}/refunding", json=REFUND_BODY)
    assert r.status_code == 401


def test_refunding_api_not_found(client, headers, test_db):
    """订单不存在 → 404。"""
    token = _system_token([PERM.ORDER_REFUND])
    r = client.post("/api/v1/internal/orders/NO-SUCH-ORDER/refunding",
                    json=REFUND_BODY, headers=headers(token))
    assert r.status_code == 404 and r.json()["code"] == errors.NOT_FOUND

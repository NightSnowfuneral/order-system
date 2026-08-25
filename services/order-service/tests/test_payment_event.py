"""支付事件消费测试（需求 5.4 步骤 8）：PaymentSucceeded → PENDING_PAYMENT → PENDING_SHIPMENT。

- process_payment_succeeded：状态机推进（paid_at + 状态日志），幂等（重复事件不重复写日志）
- 非待支付订单收到事件 → 冲突（进 DLQ 留痕）；订单不存在 → 404
- 内部只读端点 GET /api/v1/internal/orders/{order_no}：SYSTEM 可用，BUYER/MERCHANT 403
"""
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.application.order_service import OrderService
from app.infrastructure.service_client import ServiceClient
from shared import errors
from shared.exceptions import ConflictError, NotFoundError


def _db_rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _service(test_db):
    """真实 OrderService（挂真实 DB session；事件消费不调下游，client 用假地址）。"""
    session = test_db.session_factory()
    return OrderService(session, ServiceClient("http://fake:1", "http://fake:2",
                                               "http://fake:5", "x")), session


# ============================================================
# 消费 PaymentSucceeded：推进 + 幂等
# ============================================================
def test_payment_event_advances_order(client, headers, buyer, order_helper, test_db):
    """支付成功事件：PENDING_PAYMENT → PENDING_SHIPMENT，记录 paid_at + 状态日志。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    service, session = _service(test_db)
    try:
        out = service.process_payment_succeeded(
            {"order_no": order_no, "payment_no": "PAYTEST001", "amount": "99.00"})
    finally:
        session.close()
    assert out.status == "PENDING_SHIPMENT"

    row = _db_rows(test_db, "SELECT status, paid_at FROM orders WHERE order_no = :no",
                   no=order_no)[0]
    assert row[0] == "PENDING_SHIPMENT" and row[1] is not None
    logs = _db_rows(test_db, "SELECT from_status, to_status, operator, remark "
                             "FROM order_status_logs WHERE order_id = "
                             "(SELECT id FROM orders WHERE order_no = :no) ORDER BY id", no=order_no)
    assert logs[-1][0] == "PENDING_PAYMENT" and logs[-1][1] == "PENDING_SHIPMENT"
    assert logs[-1][2] == "SYSTEM" and "PAYTEST001" in logs[-1][3]


def test_payment_event_duplicate_idempotent(client, headers, buyer, order_helper, test_db):
    """重复事件（MQ 重试/重复回调）：已 PENDING_SHIPMENT → 幂等返回，不重复写日志。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    service, session = _service(test_db)
    try:
        service.process_payment_succeeded({"order_no": order_no, "payment_no": "PAYTEST001"})
        out2 = service.process_payment_succeeded({"order_no": order_no, "payment_no": "PAYTEST001"})
    finally:
        session.close()
    assert out2.status == "PENDING_SHIPMENT"

    logs = _db_rows(test_db, "SELECT COUNT(*) FROM order_status_logs WHERE order_id = "
                             "(SELECT id FROM orders WHERE order_no = :no)", no=order_no)[0][0]
    # 初始日志 + 一次支付推进（重复事件不新增日志）
    assert logs == 2


def test_payment_event_three_times_status_changed_once(client, headers, buyer, order_helper, test_db):
    """需求验收：三次相同事件 → 订单状态只修改一次（PENDING_PAYMENT→PENDING_SHIPMENT 仅一条日志）。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    service, session = _service(test_db)
    try:
        for _ in range(3):
            service.process_payment_succeeded({"order_no": order_no, "payment_no": "PAYTEST001"})
    finally:
        session.close()

    rows = _db_rows(test_db, "SELECT from_status, to_status FROM order_status_logs WHERE order_id = "
                             "(SELECT id FROM orders WHERE order_no = :no) ORDER BY id", no=order_no)
    transitions = [(f, t) for f, t in rows if f == "PENDING_PAYMENT" and t == "PENDING_SHIPMENT"]
    assert len(transitions) == 1  # 只修改一次


def test_payment_event_cancelled_order_rejected(client, headers, buyer, order_helper, test_db):
    """已取消订单收到支付成功事件 → 冲突异常（MQ 重试/DLQ 留痕，不推进）。"""
    data = order_helper["create"]()
    order_no = data["order_no"]
    order_helper["set_status"](order_no, "CANCELLED")

    service, session = _service(test_db)
    try:
        with pytest.raises(ConflictError):
            service.process_payment_succeeded({"order_no": order_no, "payment_no": "PAYTEST001"})
    finally:
        session.close()


def test_payment_event_order_not_found(test_db):
    """订单不存在 → NotFoundError。"""
    service, session = _service(test_db)
    try:
        with pytest.raises(NotFoundError):
            service.process_payment_succeeded({"order_no": "NO-SUCH-ORDER", "payment_no": "PAYTEST001"})
    finally:
        session.close()


# ============================================================
# 内部只读端点（payment-service 验证订单用）
# ============================================================
def test_internal_get_order_for_payment(client, headers, system, order_helper):
    """SYSTEM 查询订单只读快照（status/user_id/total_amount 字符串金额）。"""
    data = order_helper["create"]()
    r = client.get(f"/api/v1/internal/orders/{data['order_no']}", headers=headers(system))
    assert r.status_code == 200
    out = r.json()["data"]
    assert out["order_no"] == data["order_no"]
    assert out["status"] == "PENDING_PAYMENT"
    assert out["user_id"] == 900001
    assert Decimal(out["total_amount"]) == Decimal("99.00")
    assert out["expire_at"] is not None


def test_internal_get_order_forbidden_for_buyer_merchant(client, headers, buyer, merchant1, order_helper):
    """内部只读端点：BUYER / MERCHANT → 403（order:view 仅 SYSTEM）。"""
    data = order_helper["create"]()
    for token in (buyer, merchant1):
        r = client.get(f"/api/v1/internal/orders/{data['order_no']}", headers=headers(token))
        assert r.status_code == 403


def test_internal_get_order_missing_token(client, order_helper):
    """无 token → 401。"""
    data = order_helper["create"]()
    r = client.get(f"/api/v1/internal/orders/{data['order_no']}")
    assert r.status_code == 401


def test_internal_get_order_not_found(client, headers, system):
    """订单不存在 → 404。"""
    r = client.get("/api/v1/internal/orders/NO-SUCH-ORDER", headers=headers(system))
    assert r.status_code == 404
    assert r.json()["code"] == errors.NOT_FOUND

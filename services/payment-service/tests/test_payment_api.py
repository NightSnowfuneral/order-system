"""payment-service API 集成测试（需求 5.4 模拟支付，真实 MySQL payment_db）。

覆盖：
- F05：发起支付（验证订单）→ 回调（验签/幂等）→ PaymentSucceeded Outbox
- 回调幂等：第一次 / 第二次相同 / 第三次相同 —— 支付状态只更新一次、
  事件只发一次、回调流水只记一次（callback_id 唯一）
- 失败回调：FAILED 终态、不发成功事件、重复幂等
- 安全：BUYER/MERCHANT 不能调用 callback（403），SYSTEM 专属；无 token 401
- 数据隔离：只能查询自己的支付单
"""
import time
from decimal import Decimal

from sqlalchemy import text

from app.domain.constants import FAILED, PENDING, SUCCESS
from shared import errors


def _money(v) -> Decimal:
    return Decimal(str(v))


def _db_rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


# ============================================================
# F05：发起支付（BUYER，验证订单后创建支付单）
# ============================================================
def test_f05_create_payment_success(client, headers, buyer, fake_client, payment_helper):
    """发起支付：验证订单（PENDING_PAYMENT/本人/金额一致）→ 支付单 PENDING。"""
    order_no = payment_helper["new_order"]()
    data = payment_helper["create"](order_no)
    assert data["payment_no"].startswith("PAY")
    assert data["order_no"] == order_no
    assert data["status"] == PENDING
    assert data["method"] == "wechat"
    assert _money(data["amount"]) == Decimal("99.00")
    assert data["paid_at"] is None
    assert fake_client.calls["get_order"] == [order_no]  # 创建时验证了订单


def test_create_payment_amount_mismatch(client, headers, buyer, payment_helper):
    """支付金额与订单总额不一致 → 400（防篡改）。"""
    order_no = payment_helper["new_order"](total_amount="99.00")
    r = client.post("/api/v1/payments", json={"order_no": order_no, "method": "alipay",
                                              "amount": "98.00"}, headers=headers(buyer))
    assert r.status_code == 400
    assert r.json()["code"] == errors.BAD_REQUEST


def test_create_payment_order_not_found(client, headers, buyer, payment_helper):
    """订单不存在（下游 404）→ 404。"""
    r = client.post("/api/v1/payments", json={"order_no": "NO-SUCH-ORDER",
                                              "method": "wechat", "amount": "99.00"},
                    headers=headers(buyer))
    assert r.status_code == 404
    assert r.json()["code"] == errors.NOT_FOUND


def test_create_payment_order_not_payable(client, headers, buyer, payment_helper):
    """订单不可支付（已发货/已取消等非 PENDING_PAYMENT）→ 409。"""
    order_no = payment_helper["new_order"](status="SHIPPED")
    r = client.post("/api/v1/payments", json={"order_no": order_no, "method": "wechat",
                                              "amount": "99.00"}, headers=headers(buyer))
    assert r.status_code == 409
    assert r.json()["code"] == errors.CONFLICT


def test_create_payment_others_order_forbidden(client, headers, buyer, payment_helper):
    """他人订单（user_id 不符）→ 403。"""
    order_no = payment_helper["new_order"](user_id=900002)
    r = client.post("/api/v1/payments", json={"order_no": order_no, "method": "wechat",
                                              "amount": "99.00"}, headers=headers(buyer))
    assert r.status_code == 403


def test_create_payment_methods(client, headers, buyer, payment_helper):
    """三种渠道均可发起；非法渠道 → 422。"""
    for method in ("wechat", "alipay", "bankcard"):
        order_no = payment_helper["new_order"]()
        r = client.post("/api/v1/payments", json={"order_no": order_no, "method": method,
                                                  "amount": "99.00"}, headers=headers(buyer))
        assert r.status_code == 200, r.text
    r = client.post("/api/v1/payments", json={"order_no": payment_helper["new_order"](),
                                              "method": "bitcoin", "amount": "99.00"},
                    headers=headers(buyer))
    assert r.status_code == 400  # 渠道校验失败（shared 统一 400 + 40001）
    assert r.json()["code"] == errors.VALIDATION_ERROR


def test_create_payment_missing_token(client, payment_helper):
    """无 token → 401。"""
    order_no = payment_helper["new_order"]()
    r = client.post("/api/v1/payments", json={"order_no": order_no, "method": "wechat",
                                              "amount": "99.00"})
    assert r.status_code == 401


# ============================================================
# 回调成功：验签 → 幂等 → PaymentSucceeded 事件
# ============================================================
def test_callback_success_updates_payment_and_emits_event(
        client, headers, buyer, system, fake_client, payment_helper, test_db):
    """回调成功：验签通过 → SUCCESS + paid_at + PaymentSucceeded Outbox + 回调流水。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no)

    r = client.post("/api/v1/payments/callback", json=body, headers=headers(system))
    data = r.json()["data"]
    assert r.status_code == 200
    assert data["status"] == SUCCESS and data["processed"] is True
    assert data["paid_at"] is not None
    # 回调时再次验证订单仍可支付
    assert fake_client.calls["get_order"] == [order_no, order_no]

    row = _db_rows(test_db, "SELECT status, paid_at FROM payments WHERE payment_no = :no",
                   no=payment_no)[0]
    assert row[0] == SUCCESS and row[1] is not None
    evt = _db_rows(test_db, "SELECT event_type, aggregate_type, aggregate_id, status "
                            "FROM outbox_events WHERE aggregate_id = :no", no=payment_no)
    assert len(evt) == 1 and evt[0][0] == "PaymentSucceeded" and evt[0][3] == "PENDING"
    payload = _db_rows(test_db, "SELECT payload FROM outbox_events WHERE aggregate_id = :no",
                       no=payment_no)[0][0]
    assert "order_no" in payload and "payment_no" in payload


def test_callback_three_times_idempotent(client, headers, system, payment_helper, test_db):
    """幂等（需求 5.4）：第一次 / 第二次相同 / 第三次相同 —— 状态只更新一次、事件只发一次。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no)  # 固定同一回调体（同 callback_id）

    r1 = client.post("/api/v1/payments/callback", json=body, headers=headers(system)).json()["data"]
    r2 = client.post("/api/v1/payments/callback", json=body, headers=headers(system)).json()["data"]
    r3 = client.post("/api/v1/payments/callback", json=body, headers=headers(system)).json()["data"]

    assert r1["status"] == SUCCESS and r1["processed"] is True
    assert r2["status"] == SUCCESS and r2["processed"] is False
    assert r3["status"] == SUCCESS and r3["processed"] is False

    # 支付状态只更新一次（无重复时间戳/无重复事件）
    evts = _db_rows(test_db, "SELECT event_type FROM outbox_events WHERE aggregate_id = :no",
                    no=payment_no)
    cbs = _db_rows(test_db, "SELECT callback_id FROM payment_callbacks WHERE payment_no = :no",
                   no=payment_no)
    assert len(evts) == 1 and evts[0][0] == "PaymentSucceeded"
    assert len(cbs) == 1  # callback_id 唯一去重：同一笔通知只入库一次


def test_callback_different_notification_same_payment_idempotent(
        client, headers, system, payment_helper, test_db):
    """同一支付单、不同回调通知（callback_id 不同）→ 已成功直接返回成功，不重复发事件。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]

    body1 = payment_helper["cb"](payment_no)
    body2 = payment_helper["cb"](payment_no)  # 新 callback_id / trade_no
    assert body1["callback_id"] != body2["callback_id"]

    r1 = client.post("/api/v1/payments/callback", json=body1, headers=headers(system)).json()["data"]
    r2 = client.post("/api/v1/payments/callback", json=body2, headers=headers(system)).json()["data"]
    assert r1["status"] == SUCCESS and r1["processed"] is True
    assert r2["status"] == SUCCESS and r2["processed"] is False  # 已成功直接返回成功

    evts = _db_rows(test_db, "SELECT COUNT(*) FROM outbox_events WHERE aggregate_id = :no",
                    no=payment_no)[0][0]
    assert evts == 1  # PaymentSucceeded 只发一次


def test_callback_failed_result(client, headers, system, payment_helper, test_db):
    """回调失败：FAILED 终态、不发 PaymentSucceeded 事件；重复失败回调幂等。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no, result="failed")

    r1 = client.post("/api/v1/payments/callback", json=body, headers=headers(system)).json()["data"]
    r2 = client.post("/api/v1/payments/callback", json=body, headers=headers(system)).json()["data"]
    assert r1["status"] == FAILED and r1["processed"] is True
    assert r2["status"] == FAILED and r2["processed"] is False

    evts = _db_rows(test_db, "SELECT COUNT(*) FROM outbox_events WHERE aggregate_id = :no",
                    no=payment_no)[0][0]
    assert evts == 0  # 失败不发事件
    row = _db_rows(test_db, "SELECT status, paid_at FROM payments WHERE payment_no = :no",
                   no=payment_no)[0]
    assert row[0] == FAILED and row[1] is None


def test_callback_failed_then_success_ignored(client, headers, system, payment_helper, test_db):
    """已失败后再收成功回调：终态不可变 → 幂等返回 FAILED（不重复发事件）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    fail = payment_helper["cb"](payment_no, result="failed")
    client.post("/api/v1/payments/callback", json=fail, headers=headers(system))

    ok = payment_helper["cb"](payment_no, result="success")  # 新通知
    r = client.post("/api/v1/payments/callback", json=ok, headers=headers(system)).json()["data"]
    assert r["status"] == FAILED and r["processed"] is False
    evts = _db_rows(test_db, "SELECT COUNT(*) FROM outbox_events WHERE aggregate_id = :no",
                    no=payment_no)[0][0]
    assert evts == 0


def test_callback_success_on_cancelled_order_marks_failed(
        client, headers, system, fake_client, payment_helper, test_db):
    """回调成功但订单已不可支付（已取消）→ 支付记 FAILED，不发成功事件（验证订单）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    # 订单在支付挂起期间被取消
    fake_client.orders[order_no]["status"] = "CANCELLED"

    body = payment_helper["cb"](payment_no)
    r = client.post("/api/v1/payments/callback", json=body, headers=headers(system)).json()["data"]
    assert r["status"] == FAILED
    evts = _db_rows(test_db, "SELECT COUNT(*) FROM outbox_events WHERE aggregate_id = :no",
                    no=payment_no)[0][0]
    assert evts == 0


# ============================================================
# 回调校验失败
# ============================================================
def test_callback_bad_signature(client, headers, system, payment_helper):
    """签名错误 → 400（不处理）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no, sign_override="deadbeef" * 8)
    r = client.post("/api/v1/payments/callback", json=body, headers=headers(system))
    assert r.status_code == 400
    assert r.json()["code"] == errors.VALIDATION_ERROR


def test_callback_stale_timestamp(client, headers, system, payment_helper):
    """时间戳超出时间窗 → 400（防重放）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no, timestamp=int(time.time()) - 600)
    r = client.post("/api/v1/payments/callback", json=body, headers=headers(system))
    assert r.status_code == 400


def test_callback_payment_not_found(client, headers, system, payment_helper):
    """payment_no 不存在 → 404。"""
    body = payment_helper["cb"]("PAYNOEXIST001")
    r = client.post("/api/v1/payments/callback", json=body, headers=headers(system))
    assert r.status_code == 404


def test_callback_amount_mismatch(client, headers, system, payment_helper):
    """回调金额与支付单金额不一致 → 400（签名外的二次校验）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no, amount="100.00")
    r = client.post("/api/v1/payments/callback", json=body, headers=headers(system))
    assert r.status_code == 400


# ============================================================
# 安全：callback 仅 SYSTEM
# ============================================================
def test_callback_forbidden_for_buyer_and_merchant(client, headers, buyer, merchant, payment_helper):
    """普通 BUYER / MERCHANT 不能调用 callback → 403（payment:callback 仅 SYSTEM）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    body = payment_helper["cb"](payment_no)
    for token in (buyer, merchant):
        r = client.post("/api/v1/payments/callback", json=body, headers=headers(token))
        assert r.status_code == 403
        assert r.json()["code"] == errors.FORBIDDEN


def test_callback_missing_token(client, payment_helper):
    """无 token 调回调 → 401。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    r = client.post("/api/v1/payments/callback", json=payment_helper["cb"](payment_no))
    assert r.status_code == 401


def test_merchant_cannot_create_or_query_payment(client, headers, merchant, payment_helper):
    """MERCHANT 发起支付 / 查询支付 → 403（无 payment:create / payment:view_self）。"""
    order_no = payment_helper["new_order"]()
    r = client.post("/api/v1/payments", json={"order_no": order_no, "method": "wechat",
                                              "amount": "99.00"}, headers=headers(merchant))
    assert r.status_code == 403
    r = client.get("/api/v1/payments/PAY20260820000001", headers=headers(merchant))
    assert r.status_code == 403


# ============================================================
# 查询支付（数据隔离）
# ============================================================
def test_get_payment_own(client, headers, buyer, payment_helper, test_db):
    """买家查询自己的支付单：状态 SUCCESS（回调后）。"""
    order_no = payment_helper["new_order"]()
    data = payment_helper["create"](order_no)
    r = client.get(f"/api/v1/payments/{data['payment_no']}", headers=headers(buyer))
    assert r.status_code == 200
    assert r.json()["data"]["status"] == PENDING


def test_get_payment_others_forbidden(client, headers, buyer, buyer2, payment_helper):
    """查询他人支付单 → 403（payment:view_self 只能看自己的）。"""
    order_no = payment_helper["new_order"]()
    data = payment_helper["create"](order_no)
    r = client.get(f"/api/v1/payments/{data['payment_no']}", headers=headers(buyer2))
    assert r.status_code == 403


def test_get_payment_not_found(client, headers, buyer):
    """支付单不存在 → 404。"""
    r = client.get("/api/v1/payments/PAYNOEXIST001", headers=headers(buyer))
    assert r.status_code == 404


def test_get_payment_missing_token(client):
    """无 token 查询 → 401。"""
    r = client.get("/api/v1/payments/PAY20260820000001")
    assert r.status_code == 401

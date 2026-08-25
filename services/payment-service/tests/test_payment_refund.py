"""payment-service F09 售后退款集成测试（C-7 售后阶段：SYSTEM 执行退款）。

真实 MySQL payment_db；沿用 conftest 的 token / headers / client / payment_helper 模式。

覆盖：
- 正常退款：SUCCESS 支付单 → 200；支付单 REFUNDED、refunded_amount 累加、
  payment_refunds 落库一行
- 退款幂等（核心）：同 after_sale_no 重复请求 → 返回首笔记录，不重复扣款、
  refunded_amount 只累加一次、退款单只有一行
- 超额退款：单次 amount > 支付金额 → 409；部分退款后累计超过可退余额 → 409
- 状态守卫：PENDING / FAILED / 已退款（REFUNDED）支付单 → 409
- 越权：BUYER / MERCHANT → 403；SYSTEM 但无 payment:refund → 403；
  BUYER 即使持有 payment:refund（角色不符，仅 SYSTEM）→ 403
- 支付单解析：缺省 payment_no 按 order_no 取最新 SUCCESS；订单无已支付成功支付单 → 409
- 其他：显式 payment_no 不存在 → 404；无 token → 401

清理：本模块产生的 payment_refunds（after_sale_no 唯一键）必须删除，
payment_callbacks / outbox_events / payments 按 payment_no 一并清理
（conftest 的买家级清理兜底 payments）。
"""
import uuid
from datetime import datetime as _datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.domain.constants import FAILED, REFUNDED, SUCCESS
from shared import errors
from shared.auth import USER_TOKEN, create_token
from shared.security import PERM

# 本模块产生的测试数据（payment_no / after_sale_no）→ 模块结束统一清理
_TRACKED_PAYMENTS: list[str] = []
_TRACKED_AFTER_SALE: list[str] = []


def _money(v) -> Decimal:
    return Decimal(str(v))


def _token(uid, roles, perms, merchant_id=None):
    """签发用户 token（与 conftest._token 同模式）。"""
    from app.config import get_settings

    return create_token(
        {"user_id": uid, "username": f"u{uid}", "roles": list(roles),
         "permissions": list(perms), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        get_settings().jwt_secret,
    )


def _payment_row(test_db, payment_no):
    with test_db.engine.connect() as conn:
        return conn.execute(
            text("SELECT status, refunded_amount FROM payments WHERE payment_no = :no"),
            {"no": payment_no}).fetchone()


def _refund_rows(test_db, after_sale_no=None, payment_no=None):
    sql = ("SELECT payment_no, order_no, after_sale_no, amount, status "
           "FROM payment_refunds WHERE 1 = 1")
    params = {}
    if after_sale_no:
        sql += " AND after_sale_no = :asn"
        params["asn"] = after_sale_no
    if payment_no:
        sql += " AND payment_no = :pno"
        params["pno"] = payment_no
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


# ============================================================
# fixtures
# ============================================================
@pytest.fixture(scope="module")
def refund_system():
    """SYSTEM + payment:refund：售后执行退款（内部端点专属身份）。"""
    return _token(999, ["SYSTEM"], [PERM.PAYMENT_REFUND])


@pytest.fixture(scope="module")
def pay_success(client, headers, system, payment_helper):
    """建 SUCCESS 支付单：登记订单 → 发起支付 → SYSTEM 回调成功。返回 (payment_no, order_no)。"""

    def _make(order_no=None, amount="99.00"):
        order_no = payment_helper["new_order"](order_no=order_no)
        payment_no = payment_helper["create"](order_no, amount=amount)["payment_no"]
        _TRACKED_PAYMENTS.append(payment_no)
        body = payment_helper["cb"](payment_no, amount=amount)
        r = client.post("/api/v1/payments/callback", json=body, headers=headers(system))
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == SUCCESS
        return payment_no, order_no

    return _make


@pytest.fixture(scope="module")
def do_refund(client, headers, refund_system):
    """调内部退款端点（SYSTEM）：body 为 order_no/after_sale_no/amount，可选 payment_no。"""

    def _call(after_sale_no, order_no, payment_no=None, amount="99.00", token=None):
        _TRACKED_AFTER_SALE.append(after_sale_no)
        body = {"order_no": order_no, "after_sale_no": after_sale_no, "amount": amount}
        if payment_no:
            body["payment_no"] = payment_no
        return client.post("/api/v1/internal/payments/refund", json=body,
                           headers=headers(token or refund_system))

    return _call


@pytest.fixture(scope="module", autouse=True)
def refund_cleanup(test_db):
    """模块结束清理本文件退款数据：payment_refunds（after_sale_no UK）必须清；
    支付单/回调/Outbox 按 payment_no 清理（conftest 买家级清理兜底）。"""
    yield
    with test_db.engine.begin() as conn:
        for no in _TRACKED_AFTER_SALE:
            conn.execute(text("DELETE FROM payment_refunds WHERE after_sale_no = :no"),
                         {"no": no})
        for no in _TRACKED_PAYMENTS:
            conn.execute(text("DELETE FROM payment_callbacks WHERE payment_no = :no"),
                         {"no": no})
            conn.execute(text("DELETE FROM outbox_events WHERE aggregate_id = :no"),
                         {"no": no})
            conn.execute(text("DELETE FROM payments WHERE payment_no = :no"), {"no": no})


# ============================================================
# 正常退款
# ============================================================
def test_refund_success(pay_success, do_refund, test_db):
    """正常退款：SUCCESS 支付单 → 200；支付单 REFUNDED、refunded_amount 累加、退款单落库。"""
    payment_no, order_no = pay_success()
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r = do_refund(after_sale_no, order_no, payment_no=payment_no)
    assert r.status_code == 200, r.text
    assert r.json()["code"] == 0
    data = r.json()["data"]
    assert data["payment_no"] == payment_no
    assert data["order_no"] == order_no
    assert data["after_sale_no"] == after_sale_no
    assert _money(data["amount"]) == Decimal("99.00")
    assert data["status"] == "SUCCESS"
    assert data["refunded_at"] is not None

    row = _payment_row(test_db, payment_no)
    assert row[0] == REFUNDED
    assert _money(row[1]) == Decimal("99.00")
    rows = _refund_rows(test_db, after_sale_no=after_sale_no)
    assert len(rows) == 1
    assert rows[0][0] == payment_no and rows[0][1] == order_no
    assert _money(rows[0][3]) == Decimal("99.00") and rows[0][4] == "SUCCESS"


# ============================================================
# 退款幂等（核心需求：同 after_sale_no 只退一次）
# ============================================================
def test_refund_idempotent_same_after_sale_no(pay_success, do_refund, test_db):
    """同 after_sale_no 请求两次 → 第二次返回首笔记录；refunded_amount 只累加一次。"""
    payment_no, order_no = pay_success()
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r1 = do_refund(after_sale_no, order_no, payment_no=payment_no)
    r2 = do_refund(after_sale_no, order_no, payment_no=payment_no)
    assert r1.status_code == r2.status_code == 200
    d1, d2 = r1.json()["data"], r2.json()["data"]
    assert d1["payment_no"] == d2["payment_no"] == payment_no  # 同一笔退款记录
    assert d1["after_sale_no"] == d2["after_sale_no"] == after_sale_no
    assert d1["amount"] == d2["amount"] == "99.00"
    assert d1["status"] == d2["status"] == "SUCCESS"
    # 同一笔退款时间：首次响应为内存 utcnow 原始值，幂等回查响应为 DB 回读值；
    # MySQL DATETIME(0) 存储四舍五入微秒（可进位到下一秒），故容忍 ≤1s 差
    assert d1["refunded_at"] is not None
    t1 = _datetime.fromisoformat(d1["refunded_at"])
    t2 = _datetime.fromisoformat(d2["refunded_at"])
    assert abs((t1 - t2).total_seconds()) <= 1

    rows = _refund_rows(test_db, after_sale_no=after_sale_no)
    assert len(rows) == 1  # payment_refunds 只有一行
    row = _payment_row(test_db, payment_no)
    assert row[0] == REFUNDED
    assert _money(row[1]) == Decimal("99.00")  # 不重复扣款：只累加一次


# ============================================================
# 超额退款
# ============================================================
def test_refund_amount_exceeds_payment_conflict(pay_success, do_refund, test_db):
    """单次超额：amount > 支付金额 → 409；支付单保持 SUCCESS、无退款单。"""
    payment_no, order_no = pay_success(amount="99.00")
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r = do_refund(after_sale_no, order_no, payment_no=payment_no, amount="100.00")
    assert r.status_code == 409
    assert r.json()["code"] == errors.CONFLICT
    assert "可退余额" in r.json()["message"]

    row = _payment_row(test_db, payment_no)
    assert row[0] == SUCCESS
    assert _money(row[1]) == Decimal("0.00")
    assert _refund_rows(test_db, after_sale_no=after_sale_no) == []


def test_refund_partial_then_over_refund_conflict(pay_success, do_refund, test_db):
    """部分退款后累计超过可退余额：第一次 50 成功，第二次再退 50 → 409。"""
    payment_no, order_no = pay_success()  # 99.00
    a1 = f"AFS{uuid.uuid4().hex[:12]}"
    a2 = f"AFS{uuid.uuid4().hex[:12]}"

    r1 = do_refund(a1, order_no, payment_no=payment_no, amount="50.00")
    assert r1.status_code == 200, r1.text
    assert _money(r1.json()["data"]["amount"]) == Decimal("50.00")

    r2 = do_refund(a2, order_no, payment_no=payment_no, amount="50.00")  # 50 > 99-50
    assert r2.status_code == 409
    assert r2.json()["code"] == errors.CONFLICT

    rows = _refund_rows(test_db, payment_no=payment_no)
    assert len(rows) == 1  # 只有首笔退款成功
    row = _payment_row(test_db, payment_no)
    assert _money(row[1]) == Decimal("50.00")


def test_refund_after_full_refund_conflict(pay_success, do_refund, test_db):
    """已全额退款（REFUNDED 终态）后再次退款 → 409。"""
    payment_no, order_no = pay_success()
    a1 = f"AFS{uuid.uuid4().hex[:12]}"
    a2 = f"AFS{uuid.uuid4().hex[:12]}"

    assert do_refund(a1, order_no, payment_no=payment_no).status_code == 200
    r = do_refund(a2, order_no, payment_no=payment_no, amount="1.00")
    assert r.status_code == 409
    assert r.json()["code"] == errors.CONFLICT
    assert _refund_rows(test_db, after_sale_no=a2) == []


# ============================================================
# 状态守卫：仅 SUCCESS 可退款
# ============================================================
def test_refund_pending_payment_conflict(client, headers, system, payment_helper,
                                         do_refund, test_db):
    """PENDING 支付单退款 → 409（未支付成功不可退款）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    _TRACKED_PAYMENTS.append(payment_no)
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r = do_refund(after_sale_no, order_no, payment_no=payment_no)
    assert r.status_code == 409
    assert r.json()["code"] == errors.CONFLICT
    assert _refund_rows(test_db, after_sale_no=after_sale_no) == []


def test_refund_failed_payment_conflict(client, headers, system, payment_helper,
                                        do_refund, test_db):
    """FAILED 支付单退款 → 409（支付失败不可退款）。"""
    order_no = payment_helper["new_order"]()
    payment_no = payment_helper["create"](order_no)["payment_no"]
    _TRACKED_PAYMENTS.append(payment_no)
    r = client.post("/api/v1/payments/callback",
                    json=payment_helper["cb"](payment_no, result="failed"),
                    headers=headers(system))
    assert r.status_code == 200 and r.json()["data"]["status"] == FAILED
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r = do_refund(after_sale_no, order_no, payment_no=payment_no)
    assert r.status_code == 409
    assert r.json()["code"] == errors.CONFLICT
    assert _refund_rows(test_db, after_sale_no=after_sale_no) == []


# ============================================================
# 越权：内部端点仅 SYSTEM（payment:refund）可用
# ============================================================
def test_refund_forbidden_for_buyer_and_merchant(client, headers, buyer, merchant, pay_success):
    """BUYER / MERCHANT 调内部退款端点 → 403。"""
    payment_no, order_no = pay_success()
    body = {"order_no": order_no, "after_sale_no": f"AFS{uuid.uuid4().hex[:12]}",
            "amount": "99.00"}
    for token in (buyer, merchant):
        r = client.post("/api/v1/internal/payments/refund", json=body, headers=headers(token))
        assert r.status_code == 403
        assert r.json()["code"] == errors.FORBIDDEN


def test_refund_system_without_permission_forbidden(client, headers, system, pay_success):
    """SYSTEM 角色但无 payment:refund 权限 → 403（权限守卫）。"""
    payment_no, order_no = pay_success()
    body = {"order_no": order_no, "after_sale_no": f"AFS{uuid.uuid4().hex[:12]}",
            "amount": "99.00"}
    r = client.post("/api/v1/internal/payments/refund", json=body, headers=headers(system))
    assert r.status_code == 403
    assert r.json()["code"] == errors.FORBIDDEN


def test_refund_buyer_with_permission_role_forbidden(client, headers, pay_success):
    """BUYER 即使持有 payment:refund 权限（角色不符，仅 SYSTEM）→ 403。"""
    payment_no, order_no = pay_success()
    token = _token(900001, ["BUYER"], [PERM.PAYMENT_REFUND])
    body = {"order_no": order_no, "after_sale_no": f"AFS{uuid.uuid4().hex[:12]}",
            "amount": "99.00"}
    r = client.post("/api/v1/internal/payments/refund", json=body, headers=headers(token))
    assert r.status_code == 403
    assert r.json()["code"] == errors.FORBIDDEN


# ============================================================
# 支付单解析：缺省 payment_no 按 order_no 取最新 SUCCESS
# ============================================================
def test_refund_resolves_latest_success_payment(pay_success, do_refund, test_db):
    """缺省 payment_no：按 order_no 解析最新 SUCCESS 支付单退款。"""
    order_no = f"ORD{uuid.uuid4().hex[:10]}"
    p1, _ = pay_success(order_no=order_no)
    p2, _ = pay_success(order_no=order_no)
    assert p1 != p2
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r = do_refund(after_sale_no, order_no)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["payment_no"] == p2  # 最新一笔

    assert _payment_row(test_db, p1)[0] == SUCCESS  # 旧支付单不受影响
    assert _payment_row(test_db, p2)[0] == REFUNDED


def test_refund_order_without_success_payment_conflict(client, payment_helper, do_refund):
    """缺省 payment_no 且订单无已支付成功的支付单 → 409。"""
    order_no = payment_helper["new_order"]()  # 只登记订单，未发起支付
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"

    r = do_refund(after_sale_no, order_no)
    assert r.status_code == 409
    assert r.json()["code"] == errors.CONFLICT
    assert "无已支付成功" in r.json()["message"]


# ============================================================
# 其他
# ============================================================
def test_refund_payment_not_found(do_refund):
    """显式 payment_no 不存在 → 404。"""
    after_sale_no = f"AFS{uuid.uuid4().hex[:12]}"
    r = do_refund(after_sale_no, f"ORD{uuid.uuid4().hex[:10]}",
                  payment_no="PAY-NO-SUCH-REFUND")
    assert r.status_code == 404
    assert r.json()["code"] == errors.NOT_FOUND


def test_refund_missing_token(client):
    """无 token 调退款端点 → 401。"""
    r = client.post("/api/v1/internal/payments/refund",
                    json={"order_no": "ORD-X", "after_sale_no": "AFS-X", "amount": "99.00"})
    assert r.status_code == 401

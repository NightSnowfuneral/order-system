"""售后 API 集成测试（F09，真实 MySQL after_sale_db + 假下游客户端）。

覆盖：仅退款 / 退货退款全流程、买家越权、商家越权、重复退款、重复审核、
重复库存回补事件、非法状态流转、数据隔离、退款重试。
"""
from sqlalchemy import text

from app.domain.constants import (
    COMPLETED,
    PENDING_REVIEW,
    REFUNDING,
    REVIEW_PASSED,
    REVIEW_REJECTED,
    RETURN_SHIPPED,
)


def _rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _after_sale(test_db, after_sale_no):
    rows = _rows(test_db,
                 "SELECT status, refund_amount, refund_payment_no, rejected_reason "
                 "FROM after_sales WHERE after_sale_no = :no", no=after_sale_no)
    assert rows, f"售后单不存在: {after_sale_no}"
    return rows[0]


def _outbox(test_db, event_type, after_sale_no=None):
    # pymysql 返回 JSON 列的原始字符串，解析为 dict（行结构保持 (payload,)）
    import json
    rows = _rows(test_db,
                 "SELECT payload FROM outbox_events WHERE event_type = :et ORDER BY id",
                 et=event_type)
    got = [(json.loads(r[0]),) for r in rows]
    if after_sale_no is not None:
        got = [g for g in got if g[0].get("after_sale_no") == after_sale_no]
    return got


def _mk_order(fake_client, order_no, status="PENDING_SHIPMENT", user_id=900001,
              merchant_id=1001, total="199.00", items=None):
    fake_client.add_order(
        order_no, status=status, user_id=user_id, merchant_id=merchant_id,
        total_amount=total,
        items=items or [
            {"order_item_no": f"{order_no}-A", "sku_id": 910001, "sku_name": "商品A",
             "quantity": 2, "unit_price": "50.00", "total_price": "100.00"},
            {"order_item_no": f"{order_no}-B", "sku_id": 910002, "sku_name": "商品B",
             "quantity": 1, "unit_price": "99.00", "total_price": "99.00"},
        ],
    )
    return order_no


class TestRefundOnlyFlow:
    """仅退款：申请 → 审核通过 → 立即退款 → 完成 + 双事件（订单关闭 / 库存释放）。"""

    def test_full_flow(self, client, headers, buyer, merchant, fake_client, test_db):
        order_no = _mk_order(fake_client, "TESTRO-001")  # PENDING_SHIPMENT，总额 199
        # 1) 买家申请（整单仅退款，不传明细）
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "不想要了",
        })
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        after_sale_no = data["after_sale_no"]
        assert data["status"] == PENDING_REVIEW
        assert data["refund_amount"] == "199.00"          # 仅退款 = 订单总额
        assert len(data["items"]) == 2                     # 整单明细快照
        assert data["items"][0]["quantity"] == 2

        # 2) 商家审核通过 → 自动执行退款 → COMPLETED（同步）
        r = client.post(f"/api/v1/after-sales/{after_sale_no}/review",
                        headers=headers(merchant), json={"approve": True})
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert data["status"] == COMPLETED
        assert data["refund_payment_no"]
        # 调用链：订单迁移 REFUNDING 一次 + 退款一次
        assert len(fake_client.calls["enter_refunding"]) == 1
        assert len(fake_client.calls["refund_payment"]) == 1
        assert fake_client.calls["refund_payment"][0][1] == after_sale_no

        # 3) 双 outbox 事件（订单关闭 + 库存释放锁定）
        refunded = _outbox(test_db, "RefundCompleted", after_sale_no)
        inv = _outbox(test_db, "after_sale.inventory_refund", after_sale_no)
        assert len(refunded) == 1 and refunded[0][0]["after_sale_no"] == after_sale_no
        assert refunded[0][0]["type"] == "REFUND_ONLY"
        items = inv[0][0]["items"]
        assert {i["sku_id"]: i["quantity"] for i in items} == {910001: 2, 910002: 1}

    def test_duplicate_review_idempotent(self, client, headers, buyer, merchant,
                                         fake_client, test_db):
        """重复审核不能重复处理：第二次审核通过不再执行退款（无新增调用）。"""
        order_no = _mk_order(fake_client, "TESTRO-002")
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "重复审核测试",
        }).json()["data"]["after_sale_no"]
        path = f"/api/v1/after-sales/{no}/review"

        assert client.post(path, headers=headers(merchant),
                           json={"approve": True}).status_code == 200
        assert len(fake_client.calls["refund_payment"]) == 1
        # 重复审核通过：幂等返回（状态不变，不重复退款）
        r = client.post(path, headers=headers(merchant), json={"approve": True})
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == COMPLETED
        assert len(fake_client.calls["refund_payment"]) == 1
        assert len(fake_client.calls["enter_refunding"]) == 1

    def test_reject_then_reapply(self, client, headers, buyer, merchant, fake_client):
        """驳回（终态）后可重新申请；重复驳回幂等。"""
        order_no = _mk_order(fake_client, "TESTRO-003")
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "驳回测试",
        }).json()["data"]["after_sale_no"]
        path = f"/api/v1/after-sales/{no}/review"

        # 驳回必须填原因
        r = client.post(path, headers=headers(merchant), json={"approve": False, "reason": ""})
        assert r.status_code == 400
        # 正常驳回
        r = client.post(path, headers=headers(merchant),
                        json={"approve": False, "reason": "商品无问题"})
        assert r.status_code == 200
        assert r.json()["data"]["status"] == REVIEW_REJECTED
        assert r.json()["data"]["rejected_reason"] == "商品无问题"
        assert fake_client.calls["refund_payment"] == []
        # 重复驳回幂等
        r = client.post(path, headers=headers(merchant),
                        json={"approve": False, "reason": "再次驳回"})
        assert r.status_code == 200 and r.json()["data"]["status"] == REVIEW_REJECTED
        # 已驳回不可再审核通过
        r = client.post(path, headers=headers(merchant), json={"approve": True})
        assert r.status_code == 409
        # 驳回后可重新申请（同单同类型新售后）
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "重新申请",
        })
        assert r.status_code == 200, r.text


class TestReturnRefundFlow:
    """退货退款：申请（按明细）→ 审核通过（不退款）→ 填物流 → 确认收货 → 退款 → 完成。"""

    def test_full_flow(self, client, headers, buyer, merchant, fake_client, test_db):
        order_no = _mk_order(fake_client, "TESTRR-001", status="SHIPPED")
        # 1) 部分退货按明细允许：A 买 2 退 1 → 退款 50
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "RETURN_REFUND", "reason": "尺码不合适",
            "items": [{"order_item_no": f"{order_no}-A", "quantity": 1}],
        })
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        no = data["after_sale_no"]
        assert data["status"] == PENDING_REVIEW
        assert data["refund_amount"] == "50.00"
        assert len(data["items"]) == 1

        # 2) 审核通过：仅到 REVIEW_PASSED，不执行退款
        r = client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                        json={"approve": True})
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == REVIEW_PASSED
        assert fake_client.calls["refund_payment"] == []
        assert fake_client.calls["enter_refunding"] == []

        # 3) 填退货物流
        r = client.post(f"/api/v1/after-sales/{no}/return-ship", headers=headers(buyer),
                        json={"company": "顺丰速运", "tracking_no": "SF9000001"})
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert data["status"] == RETURN_SHIPPED
        assert data["return_company"] == "顺丰速运"

        # 4) 确认收货 → 自动退款 → COMPLETED
        r = client.post(f"/api/v1/after-sales/{no}/receive", headers=headers(merchant))
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == COMPLETED
        assert len(fake_client.calls["enter_refunding"]) == 1
        assert len(fake_client.calls["refund_payment"]) == 1
        # 库存回补事件：按退货明细（A 退 1）
        inv = _outbox(test_db, "after_sale.inventory_refund", no)
        assert inv[0][0]["type"] == "RETURN_REFUND"
        assert inv[0][0]["items"] == [{"sku_id": 910001, "quantity": 1}]
        refunded = _outbox(test_db, "RefundCompleted", no)
        assert refunded[0][0]["refund_amount"] == "50.00"

    def test_receive_duplicate_idempotent(self, client, headers, buyer, merchant,
                                          fake_client):
        """重复确认收货幂等：不重复退款。"""
        order_no = _mk_order(fake_client, "TESTRR-002", status="SHIPPED")
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "RETURN_REFUND", "reason": "重复收货测试",
            "items": [{"order_item_no": f"{order_no}-A", "quantity": 1}],
        }).json()["data"]["after_sale_no"]
        client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                    json={"approve": True})
        client.post(f"/api/v1/after-sales/{no}/return-ship", headers=headers(buyer),
                    json={"company": "中通", "tracking_no": "ZT1"})
        r = client.post(f"/api/v1/after-sales/{no}/receive", headers=headers(merchant))
        assert r.status_code == 200 and r.json()["data"]["status"] == COMPLETED
        assert len(fake_client.calls["refund_payment"]) == 1
        # 重复收货：幂等（不新增退款调用）
        r = client.post(f"/api/v1/after-sales/{no}/receive", headers=headers(merchant))
        assert r.status_code == 200 and r.json()["data"]["status"] == COMPLETED
        assert len(fake_client.calls["refund_payment"]) == 1

    def test_quantity_exceed_ordered(self, client, headers, buyer, fake_client):
        """退货数量超过购买数量：400。"""
        order_no = _mk_order(fake_client, "TESTRR-003", status="SHIPPED")
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "RETURN_REFUND", "reason": "超量",
            "items": [{"order_item_no": f"{order_no}-A", "quantity": 3}],
        })
        assert r.status_code == 400

    def test_item_not_in_order(self, client, headers, buyer, fake_client):
        """明细不属于该订单：400。"""
        order_no = _mk_order(fake_client, "TESTRR-004", status="SHIPPED")
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "RETURN_REFUND", "reason": "错明细",
            "items": [{"order_item_no": "OTHER-ORDER-ITEM", "quantity": 1}],
        })
        assert r.status_code == 400

    def test_return_refund_requires_items(self, client, headers, buyer, fake_client):
        """退货退款必须填退货明细：400。"""
        order_no = _mk_order(fake_client, "TESTRR-005", status="SHIPPED")
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "RETURN_REFUND", "reason": "没明细",
        })
        assert r.status_code == 400


class TestAuthorization:
    """越权：买家只能操作/查看自己的售后；商家只能审核/查看本商户的售后。"""

    def test_buyer_cannot_apply_for_others_order(self, client, headers, buyer2, fake_client):
        """买家越权 a：为别人的订单申请售后 → 403。"""
        order_no = _mk_order(fake_client, "TESTAUTH-01", user_id=900001)
        r = client.post("/api/v1/after-sales", headers=headers(buyer2), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "越权",
        })
        assert r.status_code == 403

    def test_buyer_cannot_view_others_after_sale(self, client, headers, buyer, buyer2,
                                                 merchant, fake_client):
        """买家越权 b：查看别人的售后 → 403；列表只含自己的。"""
        order_no = _mk_order(fake_client, "TESTAUTH-02", user_id=900001)
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "查看隔离",
        }).json()["data"]["after_sale_no"]
        # 他人查看详情 → 403
        r = client.get(f"/api/v1/after-sales/{no}", headers=headers(buyer2))
        assert r.status_code == 403
        # 列表隔离：买家2 看不到
        r = client.get("/api/v1/after-sales", headers=headers(buyer2))
        assert r.status_code == 200
        assert all(i["user_id"] == 900002 for i in r.json()["data"]["items"])
        assert no not in [i["after_sale_no"] for i in r.json()["data"]["items"]]

    def test_merchant_cannot_review_others_after_sale(self, client, headers, buyer,
                                                      merchant, merchant2, fake_client):
        """商家越权：非本商户售后 → 审核/收货均 403。"""
        order_no = _mk_order(fake_client, "TESTAUTH-03", user_id=900001, merchant_id=1001)
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "商家隔离",
        }).json()["data"]["after_sale_no"]
        r = client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant2),
                        json={"approve": True})
        assert r.status_code == 403
        r = client.post(f"/api/v1/after-sales/{no}/receive", headers=headers(merchant2))
        assert r.status_code == 403
        # 列表隔离：商家2 看不到商家1 的售后
        r = client.get("/api/v1/after-sales", headers=headers(merchant2))
        assert r.status_code == 200
        assert all(i["merchant_id"] == 1002 for i in r.json()["data"]["items"])

    def test_role_permission_gate(self, client, headers, buyer, merchant, system):
        """角色权限收窄：买家不能审核/确认收货；商家不能申请售后；内部端点仅 SYSTEM。"""
        # 买家无审核权限 → 403
        r = client.post("/api/v1/after-sales/ASX/review", headers=headers(buyer),
                        json={"approve": True})
        assert r.status_code == 403
        # 商家无申请权限 → 403
        r = client.post("/api/v1/after-sales", headers=headers(merchant), json={
            "order_no": "X", "type": "REFUND_ONLY", "reason": "x",
        })
        assert r.status_code == 403
        # 退款重试内部端点：仅 SYSTEM
        for token in (buyer, merchant):
            r = client.post("/api/v1/internal/after-sales/refund-retry",
                            headers=headers(token))
            assert r.status_code == 403
        r = client.post("/api/v1/internal/after-sales/refund-retry",
                        headers=headers(system))
        assert r.status_code == 200, r.text


class TestIllegalStateFlow:
    """非法状态流转：每步都经状态机守卫拒绝。"""

    def _mk(self, client, headers, buyer, fake_client, order_no, status, sale_type,
            items=None):
        _mk_order(fake_client, order_no, status=status)
        body = {"order_no": order_no, "type": sale_type, "reason": "非法流转"}
        if sale_type == "RETURN_REFUND":
            body["items"] = items or [{"order_item_no": f"{order_no}-A", "quantity": 1}]
        return client.post("/api/v1/after-sales", headers=headers(buyer),
                           json=body).json()["data"]["after_sale_no"]

    def test_wrong_order_status(self, client, headers, buyer, fake_client):
        """非法申请：仅退款要求已支付未发货；退货退款要求已发货/已完成。"""
        # 仅退款：订单 SHIPPED → 409
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": _mk_order(fake_client, "TESTILL-01", status="SHIPPED"),
            "type": "REFUND_ONLY", "reason": "x",
        })
        assert r.status_code == 409
        # 退货退款：订单 PENDING_SHIPMENT → 409
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": _mk_order(fake_client, "TESTILL-02", status="PENDING_SHIPMENT"),
            "type": "RETURN_REFUND", "reason": "x",
            "items": [{"order_item_no": "TESTILL-02-A", "quantity": 1}],
        })
        assert r.status_code == 409

    def test_duplicate_application(self, client, headers, buyer, fake_client):
        """重复申请：同单同类型进行中 → 409（应用层检查 + UK 兜底）。"""
        order_no = _mk_order(fake_client, "TESTILL-03")
        body = {"order_no": order_no, "type": "REFUND_ONLY", "reason": "重复申请"}
        assert client.post("/api/v1/after-sales", headers=headers(buyer),
                           json=body).status_code == 200
        r = client.post("/api/v1/after-sales", headers=headers(buyer), json=body)
        assert r.status_code == 409

    def test_receive_before_review(self, client, headers, buyer, merchant, fake_client):
        """退货退款未审核通过就确认收货 → 409。"""
        no = self._mk(client, headers, buyer, fake_client, "TESTILL-04",
                      "SHIPPED", "RETURN_REFUND")
        r = client.post(f"/api/v1/after-sales/{no}/receive", headers=headers(merchant))
        assert r.status_code == 409

    def test_return_ship_on_refund_only(self, client, headers, buyer, merchant,
                                        fake_client):
        """仅退款不能填退货物流 → 409。"""
        no = self._mk(client, headers, buyer, fake_client, "TESTILL-05",
                      "PENDING_SHIPMENT", "REFUND_ONLY")
        r = client.post(f"/api/v1/after-sales/{no}/return-ship", headers=headers(buyer),
                        json={"company": "顺丰", "tracking_no": "SF1"})
        assert r.status_code == 409

    def test_return_ship_before_review(self, client, headers, buyer, fake_client):
        """退货退款未审核通过就填物流 → 409。"""
        no = self._mk(client, headers, buyer, fake_client, "TESTILL-06",
                      "SHIPPED", "RETURN_REFUND")
        r = client.post(f"/api/v1/after-sales/{no}/return-ship", headers=headers(buyer),
                        json={"company": "顺丰", "tracking_no": "SF1"})
        assert r.status_code == 409

    def test_approve_rejected(self, client, headers, buyer, merchant, fake_client):
        """已驳回售后不可再审核通过 → 409。"""
        no = self._mk(client, headers, buyer, fake_client, "TESTILL-07",
                      "PENDING_SHIPMENT", "REFUND_ONLY")
        client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                    json={"approve": False, "reason": "驳回"})
        r = client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                        json={"approve": True})
        assert r.status_code == 409


class TestRefundRetry:
    """退款重试：下游失败后停留，调度器/手动触发幂等推进至完成。"""

    def test_order_down_retry(self, client, headers, buyer, merchant, fake_client,
                              test_db, system):
        """订单迁移失败：审核通过后停留 REVIEW_PASSED，重试后推进至 COMPLETED。"""
        order_no = _mk_order(fake_client, "TESTRETRY-01")
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "重试测试",
        }).json()["data"]["after_sale_no"]
        # 下游不可用 → 审核接口 503，售后停留 REVIEW_PASSED（审核结果已落库）
        fake_client.downstream_down = True
        r = client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                        json={"approve": True})
        assert r.status_code == 503
        assert _after_sale(test_db, no)[0] == REVIEW_PASSED
        assert fake_client.calls["refund_payment"] == []
        # 下游恢复 → 手动触发重试 → COMPLETED
        fake_client.downstream_down = False
        r = client.post("/api/v1/internal/after-sales/refund-retry",
                        headers=headers(system))
        assert r.status_code == 200
        assert _after_sale(test_db, no)[0] == COMPLETED
        assert len(fake_client.calls["refund_payment"]) == 1

    def test_payment_down_retry(self, client, headers, buyer, merchant, fake_client,
                                test_db, system):
        """退款执行失败：售后进入 REFUNDING，重试后推进至 COMPLETED（退款幂等）。"""
        order_no = _mk_order(fake_client, "TESTRETRY-02")
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "REFUND_ONLY", "reason": "退款重试",
        }).json()["data"]["after_sale_no"]
        fake_client.refund_fail_status = 409
        r = client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                        json={"approve": True})
        assert r.status_code == 409
        # 订单已 REFUNDING，售后停留 REFUNDING（等待重试）
        assert _after_sale(test_db, no)[0] == REFUNDING
        assert len(fake_client.calls["enter_refunding"]) == 1
        # 支付侧恢复 → 重试 → COMPLETED；重复执行不产生重复退款
        fake_client.refund_fail_status = None
        r = client.post("/api/v1/internal/after-sales/refund-retry",
                        headers=headers(system))
        assert r.status_code == 200
        assert _after_sale(test_db, no)[0] == COMPLETED
        # 退款幂等：第一次失败调用不计入成功，重试后成功退款仅一笔
        assert len(fake_client.refunds) == 1
        # 再次重试：无新业务影响（支付侧幂等返回首笔，不产生新退款）
        r = client.post("/api/v1/internal/after-sales/refund-retry",
                        headers=headers(system))
        assert r.status_code == 200
        assert len(fake_client.refunds) == 1

    def test_retry_does_not_advance_waiting_states(self, client, headers, buyer, merchant,
                                                   fake_client, test_db, system):
        """重试不推进等待态：退货退款等买家填物流/商家收货不自动执行退款。"""
        order_no = _mk_order(fake_client, "TESTRETRY-03", status="SHIPPED")
        no = client.post("/api/v1/after-sales", headers=headers(buyer), json={
            "order_no": order_no, "type": "RETURN_REFUND", "reason": "等待",
            "items": [{"order_item_no": f"{order_no}-A", "quantity": 1}],
        }).json()["data"]["after_sale_no"]
        # 审核通过（等待买家物流）
        client.post(f"/api/v1/after-sales/{no}/review", headers=headers(merchant),
                    json={"approve": True})
        # 填物流（等待商家收货）
        client.post(f"/api/v1/after-sales/{no}/return-ship", headers=headers(buyer),
                    json={"company": "顺丰", "tracking_no": "SF2"})
        assert _after_sale(test_db, no)[0] == RETURN_SHIPPED
        # 重试：两个等待态均不被自动推进，不产生退款
        r = client.post("/api/v1/internal/after-sales/refund-retry",
                        headers=headers(system))
        assert r.status_code == 200
        assert _after_sale(test_db, no)[0] == RETURN_SHIPPED
        assert fake_client.calls["refund_payment"] == []

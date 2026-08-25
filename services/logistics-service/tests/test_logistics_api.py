"""logistics-service API 集成测试（真实 logistics_db + 假下游 order-service）。

覆盖需求 5.5（F06 发货 / 物流查询 / 状态同步）：
- 创建物流单（内部 SYSTEM）：成功 / 幂等 / 订单不存在 / 商家不符 / 下游不可用 / 权限
- 查询物流（BUYER view_self）：自己的 / 他人 403 / 未发货 404 / 商家 403
- 状态同步（SYSTEM sync）：推进 / 幂等 / 回退 409 / 非法目标 422 / 权限
- 内部只读：有 / 无（data=null）
"""


# ============================================================
# 创建物流单（内部端点 POST /api/v1/internal/shipments）
# ============================================================
class TestCreateShipment:
    def test_create_success(self, client, headers, shipment_helper):
        """商家发货：创建物流单即 SHIPPED，记录发货时间。"""
        order_no = shipment_helper["new_order"]()
        data = shipment_helper["create"](order_no)

        assert data["order_no"] == order_no
        assert data["company"] == "顺丰速运"
        assert data["tracking_no"] == "SF1234567890"
        assert data["status"] == "SHIPPED"
        assert data["shipped_at"] is not None          # 需求：记录发货时间
        assert data["shipment_no"].startswith("LS")    # 业务单号生成
        assert data["processed"] is True

    def test_create_idempotent(self, client, headers, shipment_helper):
        """重复发货幂等：同一订单返回已有物流单（processed=False）。"""
        order_no = shipment_helper["new_order"]()
        first = shipment_helper["create"](order_no)
        second = shipment_helper["create"](order_no, tracking_no="SF-OTHER-123")

        assert second["shipment_no"] == first["shipment_no"]
        assert second["tracking_no"] == first["tracking_no"]  # 以首次为准
        assert second["processed"] is False

    def test_create_order_not_found(self, client, headers, shipment_helper, system):
        r = client.post("/api/v1/internal/shipments", json={
            "order_no": "SO-NOT-EXIST", "carrier": "顺丰", "tracking_no": "SF1",
            "merchant_id": 1001,
        }, headers=headers(system))
        assert r.status_code == 404
        assert r.json()["code"] == 40400

    def test_create_merchant_mismatch(self, client, headers, shipment_helper, system):
        """防御校验：物流单商家必须与订单商家一致。"""
        order_no = shipment_helper["new_order"](merchant_id=1001)
        r = client.post("/api/v1/internal/shipments", json={
            "order_no": order_no, "carrier": "顺丰", "tracking_no": "SF1",
            "merchant_id": 9999,  # 与订单商家不符
        }, headers=headers(system))
        assert r.status_code == 400

    def test_create_downstream_down(self, client, headers, shipment_helper, fake_client, system):
        order_no = shipment_helper["new_order"]()
        fake_client.downstream_down = True
        r = client.post("/api/v1/internal/shipments", json={
            "order_no": order_no, "carrier": "顺丰", "tracking_no": "SF1",
            "merchant_id": 1001,
        }, headers=headers(system))
        assert r.status_code == 503

    def test_create_forbidden_for_non_system(self, client, headers, shipment_helper, buyer, merchant):
        order_no = shipment_helper["new_order"]()
        body = {"order_no": order_no, "carrier": "顺丰", "tracking_no": "SF1", "merchant_id": 1001}
        for token in (buyer, merchant):
            r = client.post("/api/v1/internal/shipments", json=body, headers=headers(token))
            assert r.status_code == 403, token


# ============================================================
# 查询物流（BUYER view_self）
# ============================================================
class TestGetShipment:
    def test_get_own(self, client, headers, shipment_helper, buyer):
        order_no = shipment_helper["new_order"](user_id=900001)
        shipment_helper["create"](order_no)
        r = client.get(f"/api/v1/logistics/shipments/{order_no}", headers=headers(buyer))
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["order_no"] == order_no
        assert data["company"] == "顺丰速运"
        assert data["tracking_no"] == "SF1234567890"

    def test_get_others_forbidden(self, client, headers, shipment_helper, buyer, buyer2):
        """BUYER 只能查自己的订单物流（他人订单 403）。"""
        order_no = shipment_helper["new_order"](user_id=900001)
        shipment_helper["create"](order_no)
        r = client.get(f"/api/v1/logistics/shipments/{order_no}", headers=headers(buyer2))
        assert r.status_code == 403
        assert r.json()["code"] == 40300

    def test_get_not_shipped(self, client, headers, shipment_helper, buyer):
        """未发货：无物流单 → 404。"""
        order_no = shipment_helper["new_order"](user_id=900001)
        r = client.get(f"/api/v1/logistics/shipments/{order_no}", headers=headers(buyer))
        assert r.status_code == 404

    def test_get_merchant_forbidden(self, client, headers, shipment_helper, merchant):
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)
        r = client.get(f"/api/v1/logistics/shipments/{order_no}", headers=headers(merchant))
        assert r.status_code == 403

    def test_get_order_not_found(self, client, headers, buyer):
        r = client.get("/api/v1/logistics/shipments/SO-NOT-EXIST", headers=headers(buyer))
        assert r.status_code == 404


# ============================================================
# 物流状态同步（SYSTEM sync）
# ============================================================
class TestSyncShipment:
    def test_sync_transit_delivered(self, client, headers, shipment_helper, system):
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)

        r = client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": "IN_TRANSIT"},
                        headers=headers(system))
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "IN_TRANSIT"

        r = client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": "DELIVERED"},
                        headers=headers(system))
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "DELIVERED"

    def test_sync_idempotent(self, client, headers, shipment_helper, system):
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)
        for _ in range(2):
            r = client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": "IN_TRANSIT"},
                            headers=headers(system))
            assert r.status_code == 200
            assert r.json()["data"]["status"] == "IN_TRANSIT"

    def test_sync_rollback_conflict(self, client, headers, shipment_helper, system):
        """已送达后回退非法 → 409。"""
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)
        for st in ("IN_TRANSIT", "DELIVERED"):
            client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": st},
                        headers=headers(system))
        r = client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": "IN_TRANSIT"},
                        headers=headers(system))
        assert r.status_code == 409

    def test_sync_invalid_target(self, client, headers, shipment_helper, system):
        """sync 只接受 IN_TRANSIT / DELIVERED（schema 校验）。"""
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)
        r = client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": "SHIPPED"},
                        headers=headers(system))
        assert r.status_code == 400

    def test_sync_not_found(self, client, headers, system):
        r = client.post("/api/v1/logistics/shipments/SO-NOT-EXIST/sync", json={"status": "IN_TRANSIT"},
                        headers=headers(system))
        assert r.status_code == 404

    def test_sync_forbidden_for_buyer(self, client, headers, shipment_helper, buyer):
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)
        r = client.post(f"/api/v1/logistics/shipments/{order_no}/sync", json={"status": "IN_TRANSIT"},
                        headers=headers(buyer))
        assert r.status_code == 403


# ============================================================
# 内部只读（order-service 详情聚合）
# ============================================================
class TestGetShipmentInternal:
    def test_internal_has_shipment(self, client, headers, shipment_helper, system):
        order_no = shipment_helper["new_order"]()
        shipment_helper["create"](order_no)
        r = client.get(f"/api/v1/internal/shipments/{order_no}", headers=headers(system))
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["status"] == "SHIPPED"
        assert data["tracking_no"] == "SF1234567890"

    def test_internal_no_shipment_null(self, client, headers, shipment_helper, system):
        """未发货：data=null（订单详情聚合降级）。"""
        order_no = shipment_helper["new_order"]()
        r = client.get(f"/api/v1/internal/shipments/{order_no}", headers=headers(system))
        assert r.status_code == 200
        assert r.json()["data"] is None

    def test_internal_forbidden_for_others(self, client, headers, shipment_helper, buyer):
        order_no = shipment_helper["new_order"]()
        r = client.get(f"/api/v1/internal/shipments/{order_no}", headers=headers(buyer))
        assert r.status_code == 403

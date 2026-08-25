"""OrderShipped 消费测试（需求 5.5 F06）：发货事件 → 库存确认扣减（locked→sold）。

- 正常消费：逐 SKU confirm（预占 RESERVED→CONFIRMED、库存 locked 减 sold 增、日志落库）
- 幂等：同一事件重复投递不重复扣减（biz_key 预查）
- 异常：payload 缺字段 → ValueError（MQ 层转重试/DLQ）；预占不存在 → NotFoundError
"""
import uuid

import pytest
from sqlalchemy import text

from app.consumer import handle_order_shipped
from shared.exceptions import NotFoundError


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def _rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _reserve(test_db, stock_factory, sku_id: int, order_no: str, quantity: int = 2,
             merchant_id: int = 1001):
    """自建库存 + 预占（模拟下单流程，直接 SQL 建预占记录）。"""
    stock_factory(sku_id, merchant_id, available=100)
    with test_db.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO inventory_reservation "
            "(order_no, sku_id, merchant_id, quantity, status, created_at, updated_at) "
            "VALUES (:o, :s, :m, :q, 'RESERVED', UTC_TIMESTAMP(), UTC_TIMESTAMP())"
        ), {"o": order_no, "s": sku_id, "m": merchant_id, "q": quantity})
        conn.execute(text(
            "UPDATE inventory SET locked = locked + :q WHERE sku_id = :s"
        ), {"q": quantity, "s": sku_id})


def _ship_payload(order_no: str, items: list[dict]) -> dict:
    """构造 OrderShipped 事件体（与 order-service Outbox payload 结构一致）。"""
    return {"payload": {
        "order_no": order_no, "merchant_id": 1001, "carrier": "顺丰速运",
        "tracking_no": "SF1234567890", "shipped_at": "2026-08-21T06:00:00",
        "items": items,
    }}


class TestConsumeOrderShipped:
    def test_confirm_on_ship(self, test_db, stock_factory):
        """发货事件消费：预占确认扣减（RESERVED→CONFIRMED，locked→sold，日志落库）。"""
        order_no = uniq("SHIP")
        sku_id = 930001
        _reserve(test_db, stock_factory, sku_id, order_no)

        handle_order_shipped(_ship_payload(order_no, [{"sku_id": sku_id, "quantity": 2}]))

        res = _rows(test_db, "SELECT status FROM inventory_reservation WHERE order_no = :o",
                    o=order_no)[0]
        assert res[0] == "CONFIRMED"
        inv = _rows(test_db, "SELECT available, locked, sold FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1], inv[2]) == (100, 0, 2)  # locked 减、sold 增
        logs = _rows(test_db, "SELECT op_type, biz_key FROM inventory_log WHERE sku_id = :s "
                              "AND biz_no = :o", s=sku_id, o=order_no)
        assert len(logs) == 1 and logs[0][0] == "confirm"

    def test_confirm_idempotent(self, test_db, stock_factory):
        """重复投递幂等：第二次不重复扣减（sold 仍为 2，日志仅一条）。"""
        order_no = uniq("SHIPIDEM")
        sku_id = 930002
        _reserve(test_db, stock_factory, sku_id, order_no)
        msg = _ship_payload(order_no, [{"sku_id": sku_id, "quantity": 2}])

        handle_order_shipped(msg)
        handle_order_shipped(msg)  # 重复投递

        inv = _rows(test_db, "SELECT sold FROM inventory WHERE sku_id = :s", s=sku_id)[0]
        assert inv[0] == 2
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s "
                              "AND biz_no = :o AND op_type = 'confirm'", s=sku_id, o=order_no)[0][0]
        assert logs == 1

    def test_confirm_multi_skus(self, test_db, stock_factory):
        """多 SKU 订单：逐个确认扣减。"""
        order_no = uniq("SHIPMULTI")
        sku_a, sku_b = 930003, 930004
        _reserve(test_db, stock_factory, sku_a, order_no, quantity=1)
        _reserve(test_db, stock_factory, sku_b, order_no, quantity=3)

        handle_order_shipped(_ship_payload(order_no, [
            {"sku_id": sku_a, "quantity": 1}, {"sku_id": sku_b, "quantity": 3},
        ]))

        inv_a = _rows(test_db, "SELECT sold FROM inventory WHERE sku_id = :s", s=sku_a)[0]
        inv_b = _rows(test_db, "SELECT sold FROM inventory WHERE sku_id = :s", s=sku_b)[0]
        assert inv_a[0] == 1 and inv_b[0] == 3

    def test_payload_missing_fields(self):
        """payload 缺 order_no/items：抛 ValueError（MQ 层重试 → DLQ 留痕）。"""
        with pytest.raises(ValueError):
            handle_order_shipped({"payload": {"order_no": "X"}})
        with pytest.raises(ValueError):
            handle_order_shipped({"payload": {}})

    def test_reservation_not_found(self, test_db, stock_factory):
        """订单无预占记录：confirm 抛 NotFoundError（MQ 层重试 → DLQ 留痕）。"""
        order_no = uniq("SHIPNORES")
        stock_factory(930005, 1001, available=100)
        with pytest.raises(NotFoundError):
            handle_order_shipped(_ship_payload(order_no, [{"sku_id": 930005, "quantity": 1}]))

"""售后退货回补消费测试（需求 5.5 F09，C-7 售后阶段）：退款完成事件 → 库存回补。

- REFUND_ONLY：释放锁定库存（locked → available，复用取消链路幂等 order_no+sku_id+release）
- RETURN_REFUND：已售回补（sold → available，after_sale_no+sku_id+refund 幂等）
- 幂等：同一事件重复投递不重复回补（biz_key 预查）
- 异常：未知 type → ValueError（MQ 层转重试/DLQ）；补超（释放量>锁定 / 回补量>已售）→
  异常且整个事务回滚（不出现部分回补）
"""
import uuid

import pytest
from sqlalchemy import text

from app.consumer import handle_after_sale_refund
from shared.exceptions import ConflictError, InternalServerError


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def _rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _reserve(test_db, stock_factory, sku_id: int, order_no: str, quantity: int = 2,
             merchant_id: int = 1001):
    """自建库存 + 预占（模拟下单流程：先扣减库存入锁定，直接 SQL 建预占记录）。"""
    stock_factory(sku_id, merchant_id, available=100)
    with test_db.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO inventory_reservation "
            "(order_no, sku_id, merchant_id, quantity, status, created_at, updated_at) "
            "VALUES (:o, :s, :m, :q, 'RESERVED', UTC_TIMESTAMP(), UTC_TIMESTAMP())"
        ), {"o": order_no, "s": sku_id, "m": merchant_id, "q": quantity})
        conn.execute(text(
            "UPDATE inventory SET available = available - :q, locked = locked + :q "
            "WHERE sku_id = :s"
        ), {"q": quantity, "s": sku_id})


def _sell(test_db, stock_factory, sku_id: int, order_no: str, quantity: int = 2,
          merchant_id: int = 1001):
    """自建库存 + 预占 + 确认（模拟 下单→发货 全流程，库存处于已售状态 sold）。"""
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
        conn.execute(text(
            "UPDATE inventory SET locked = locked - :q, sold = sold + :q WHERE sku_id = :s"
        ), {"q": quantity, "s": sku_id})
        conn.execute(text(
            "UPDATE inventory_reservation SET status = 'CONFIRMED' "
            "WHERE order_no = :o AND sku_id = :s"
        ), {"o": order_no, "s": sku_id})


def _refund_payload(after_sale_no: str, order_no: str, sale_type: str,
                    items: list[dict]) -> dict:
    """构造 after_sale.inventory_refund 事件体（与 after-sale-service 约定 payload 结构一致）。"""
    return {"payload": {
        "after_sale_no": after_sale_no, "order_no": order_no,
        "type": sale_type, "items": items,
    }}


class TestConsumeAfterSaleRefund:
    def test_refund_only_releases_locked(self, test_db, stock_factory):
        """仅退款：消费后锁定释放（locked→available），预占 RELEASED，release 流水落库。"""
        order_no = uniq("RO")
        after_sale_no = uniq("ASRO")
        sku_id = 940001
        _reserve(test_db, stock_factory, sku_id, order_no, quantity=2)

        handle_after_sale_refund(_refund_payload(after_sale_no, order_no, "REFUND_ONLY",
                                                 [{"sku_id": sku_id, "quantity": 2}]))

        inv = _rows(test_db, "SELECT available, locked, sold FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1], inv[2]) == (100, 0, 0)  # 锁定释放回可售
        res = _rows(test_db, "SELECT status FROM inventory_reservation WHERE order_no = :o",
                    o=order_no)[0]
        assert res[0] == "RELEASED"
        logs = _rows(test_db, "SELECT op_type, biz_no FROM inventory_log WHERE sku_id = :s "
                              "AND op_type = 'release'", s=sku_id)
        assert len(logs) == 1 and logs[0][0] == "release" and logs[0][1] == order_no

    def test_refund_only_idempotent(self, test_db, stock_factory):
        """仅退款重复事件（核心需求）：只回补一次（available 不超初始量，流水仅一条）。"""
        order_no = uniq("ROIDEM")
        after_sale_no = uniq("ASROIDEM")
        sku_id = 940002
        _reserve(test_db, stock_factory, sku_id, order_no, quantity=2)
        msg = _refund_payload(after_sale_no, order_no, "REFUND_ONLY",
                              [{"sku_id": sku_id, "quantity": 2}])

        handle_after_sale_refund(msg)
        handle_after_sale_refund(msg)  # 重复投递

        inv = _rows(test_db, "SELECT available, locked FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1]) == (100, 0)  # 只回补一次，无超额
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s "
                              "AND op_type = 'release' AND biz_no = :o", s=sku_id,
                     o=order_no)[0][0]
        assert logs == 1

    def test_return_refund_restores_sold(self, test_db, stock_factory):
        """退货退款：消费后已售回补（sold→available），refund 流水落库（biz_key 幂等键）。"""
        order_no = uniq("RR")
        after_sale_no = uniq("ASRR")
        sku_id = 940003
        _sell(test_db, stock_factory, sku_id, order_no, quantity=3)

        handle_after_sale_refund(_refund_payload(after_sale_no, order_no, "RETURN_REFUND",
                                                 [{"sku_id": sku_id, "quantity": 3}]))

        inv = _rows(test_db, "SELECT available, locked, sold FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1], inv[2]) == (103, 0, 0)  # 已售回补至可售
        logs = _rows(test_db,
                     "SELECT op_type, biz_no, biz_key, before_sold, after_sold, "
                     "before_available, after_available FROM inventory_log "
                     "WHERE sku_id = :s AND op_type = 'refund'", s=sku_id)
        assert len(logs) == 1
        assert logs[0][0] == "refund" and logs[0][1] == after_sale_no
        assert logs[0][2] == f"{after_sale_no}+{sku_id}+refund"
        assert (logs[0][3], logs[0][4]) == (3, 0)
        assert (logs[0][5], logs[0][6]) == (100, 103)

    def test_return_refund_idempotent(self, test_db, stock_factory):
        """退货退款重复事件：只回补一次（sold 不减超，refund 流水仅一条）。"""
        order_no = uniq("RRIDEM")
        after_sale_no = uniq("ASRRIDEM")
        sku_id = 940004
        _sell(test_db, stock_factory, sku_id, order_no, quantity=2)
        msg = _refund_payload(after_sale_no, order_no, "RETURN_REFUND",
                              [{"sku_id": sku_id, "quantity": 2}])

        handle_after_sale_refund(msg)
        handle_after_sale_refund(msg)  # 重复投递

        inv = _rows(test_db, "SELECT available, sold FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1]) == (102, 0)  # 只回补一次
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s "
                              "AND op_type = 'refund' AND biz_no = :a", s=sku_id,
                     a=after_sale_no)[0][0]
        assert logs == 1

    def test_unknown_type_raises_value_error(self, test_db, stock_factory):
        """未知售后类型：抛 ValueError（MQ 层重试 → DLQ 留痕），库存不受影响。"""
        order_no = uniq("ROBAD")
        after_sale_no = uniq("ASROBAD")
        sku_id = 940005
        _reserve(test_db, stock_factory, sku_id, order_no, quantity=2)

        with pytest.raises(ValueError):
            handle_after_sale_refund(_refund_payload(after_sale_no, order_no, "EXCHANGE",
                                                     [{"sku_id": sku_id, "quantity": 2}]))

        inv = _rows(test_db, "SELECT available, locked FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1]) == (98, 2)  # 未释放（100 - 2 锁定）
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s",
                     s=sku_id)[0][0]
        assert logs == 0

    def test_payload_missing_fields(self):
        """payload 缺 after_sale_no/order_no/type/items：抛 ValueError（MQ 层重试 → DLQ 留痕）。"""
        with pytest.raises(ValueError):
            handle_after_sale_refund({"payload": {"after_sale_no": "X", "order_no": "Y",
                                                  "type": "REFUND_ONLY"}})
        with pytest.raises(ValueError):
            handle_after_sale_refund({"payload": {}})

    def test_refund_only_overflow_locked(self, test_db, stock_factory):
        """仅退款补超（事件数量 > 锁定量）：InternalServerError，整个事务回滚库存不变。"""
        order_no = uniq("ROOVER")
        after_sale_no = uniq("ASROOVER")
        sku_id = 940006
        _reserve(test_db, stock_factory, sku_id, order_no, quantity=2)

        with pytest.raises(InternalServerError):
            handle_after_sale_refund(_refund_payload(after_sale_no, order_no, "REFUND_ONLY",
                                                     [{"sku_id": sku_id, "quantity": 5}]))

        inv = _rows(test_db, "SELECT available, locked FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1]) == (98, 2)  # 回滚：未释放（100 - 2 锁定）
        res = _rows(test_db, "SELECT status FROM inventory_reservation WHERE order_no = :o",
                    o=order_no)[0]
        assert res[0] == "RESERVED"  # 预占状态机一并回滚
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s",
                     s=sku_id)[0][0]
        assert logs == 0

    def test_return_refund_overflow_sold(self, test_db, stock_factory):
        """退货退款补超（事件数量 > 已售量）：ConflictError，事务回滚库存不变。"""
        order_no = uniq("RROVER")
        after_sale_no = uniq("ASRROVER")
        sku_id = 940007
        stock_factory(sku_id, 1001, available=100)  # 未售出，sold=0

        with pytest.raises(ConflictError):
            handle_after_sale_refund(_refund_payload(after_sale_no, order_no, "RETURN_REFUND",
                                                     [{"sku_id": sku_id, "quantity": 2}]))

        inv = _rows(test_db, "SELECT available, sold FROM inventory WHERE sku_id = :s",
                    s=sku_id)[0]
        assert (inv[0], inv[1]) == (100, 0)  # 未回补
        logs = _rows(test_db, "SELECT COUNT(*) FROM inventory_log WHERE sku_id = :s",
                     s=sku_id)[0][0]
        assert logs == 0

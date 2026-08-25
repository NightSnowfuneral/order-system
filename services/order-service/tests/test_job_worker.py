"""订单后台任务 F08 测试（OrderJobWorker / OrderJobScheduler / 手动触发 API）。

覆盖验收：
- 正常执行：expire_at 已过 → 执行 worker → CANCELLED + 库存回补 + 状态日志 + cancelled_at
- 重复执行：不重复迁移、不重复释放库存（幂等）
- 异常重试：释放库存失败 → 订单已取消未回补 → 下轮补偿释放成功（最终一致）
- 数据一致性：状态变更必经状态机、日志不重复、多订单批处理互不影响
- 自动确认：SHIPPED 超 7 天 → COMPLETED（completed_at）；未到期/非 SHIPPED 不动；重复幂等
- 权限：BUYER / MERCHANT 不能调用任务接口（403），SYSTEM 可手动触发
"""
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.application.job_worker import OrderJobWorker
from app.scheduler import OrderJobScheduler
from shared.db import utcnow

NOW = utcnow()


@pytest.fixture(autouse=True, scope="module")
def shield_seed_orders(test_db):
    """worker 全量扫描会命中 seed 演示订单（8/20 创建已自然过期）——拨到未来隔离，
    保证任务只处理测试买家订单（测试确定性），演示数据不受任务影响。"""
    with test_db.engine.begin() as conn:
        conn.execute(text(
            "UPDATE orders SET expire_at = DATE_ADD(UTC_TIMESTAMP(), INTERVAL 1 DAY) "
            "WHERE user_id NOT IN (900001, 900002) AND status = 'PENDING_PAYMENT'"))
    yield


@pytest.fixture(autouse=True)
def clean_test_orders(test_db):
    """worker 是全库扫描：每个用例前清空测试买家订单，保证计数与补偿命中确定性。"""
    with test_db.engine.begin() as conn:
        for uid in (900001, 900002):
            conn.execute(text(
                "DELETE FROM order_status_logs WHERE order_id IN "
                "(SELECT id FROM orders WHERE user_id = :u)"), {"u": uid})
            conn.execute(text(
                "DELETE FROM order_items WHERE order_id IN "
                "(SELECT id FROM orders WHERE user_id = :u)"), {"u": uid})
            for no in [r[0] for r in conn.execute(
                    text("SELECT order_no FROM orders WHERE user_id = :u"), {"u": uid})]:
                conn.execute(text("DELETE FROM outbox_events WHERE aggregate_id = :no"),
                             {"no": no})
            conn.execute(text("DELETE FROM orders WHERE user_id = :u"), {"u": uid})
    yield


def _rows(test_db, sql, **params):
    with test_db.engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


def _expire(test_db, order_no: str, delta: timedelta):
    """把订单 expire_at 拨到指定偏移（过去=超时；未来=未到期）。"""
    with test_db.engine.begin() as conn:
        conn.execute(text("UPDATE orders SET expire_at = :t WHERE order_no = :no"),
                     {"t": NOW + delta, "no": order_no})


def _shipped_at(test_db, order_no: str, days: int):
    """把订单 shipped_at 拨到 N 天前（SHIPPED 状态配合 auto_confirm 判定）。"""
    with test_db.engine.begin() as conn:
        conn.execute(text("UPDATE orders SET shipped_at = :t WHERE order_no = :no"),
                     {"t": NOW - timedelta(days=days), "no": order_no})


def _order_row(test_db, order_no: str, cols: str = "status"):
    return _rows(test_db, f"SELECT {cols} FROM orders WHERE order_no = :no",
                 no=order_no)[0]


def _log_count(test_db, order_no: str, to_status: str) -> int:
    return _rows(test_db,
                 "SELECT COUNT(*) FROM order_status_logs WHERE order_id = "
                 "(SELECT id FROM orders WHERE order_no = :no) AND to_status = :s",
                 no=order_no, s=to_status)[0][0]


# ============================================================
# 任务 1：超时取消（PENDING_PAYMENT → CANCELLED + 释放库存）
# ============================================================
class TestCancelExpired:
    def test_normal_execution(self, order_helper, fake_client, test_db):
        """正常执行：expire_at 已过 → CANCELLED + 库存回补 + 状态日志 + cancelled_at。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 2}])
        order_no = data["order_no"]
        _expire(test_db, order_no, timedelta(minutes=-5))

        processed = OrderJobWorker(fake_client).run_cancel_expired(NOW)

        assert processed == 1
        assert _order_row(test_db, order_no)[0] == "CANCELLED"
        # 库存正确回补（按明细幂等释放）
        assert (sku, order_no, 2) in fake_client.calls["release"]
        # 状态日志：初始 PENDING_PAYMENT + 超时取消一条，无重复
        assert _log_count(test_db, order_no, "CANCELLED") == 1
        # 数据一致性：cancelled_at 落库、operator=SYSTEM
        row = _order_row(test_db, order_no, "cancelled_at")
        assert row[0] is not None
        op = _rows(test_db,
                   "SELECT operator, operator_type, remark FROM order_status_logs "
                   "WHERE order_id=(SELECT id FROM orders WHERE order_no=:no) "
                   "AND to_status='CANCELLED'", no=order_no)[0]
        assert op[0] == "SYSTEM" and op[2] == "超时未支付，系统取消"

    def test_not_expired_untouched(self, order_helper, fake_client, test_db):
        """expire_at 未到：不处理。"""
        data = order_helper["create"]()
        _expire(test_db, data["order_no"], timedelta(minutes=+10))

        processed = OrderJobWorker(fake_client).run_cancel_expired(NOW)

        assert processed == 0
        assert _order_row(test_db, data["order_no"])[0] == "PENDING_PAYMENT"
        assert fake_client.calls["release"] == []

    def test_repeat_execution_idempotent(self, order_helper, fake_client, test_db):
        """重复执行：不再迁移、不再释放库存（无重复业务影响）。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
        _expire(test_db, data["order_no"], timedelta(minutes=-5))
        worker = OrderJobWorker(fake_client)

        assert worker.run_cancel_expired(NOW) == 1
        releases_after_first = len(fake_client.calls["release"])

        assert worker.run_cancel_expired(NOW) == 0
        assert _order_row(test_db, data["order_no"])[0] == "CANCELLED"
        assert len(fake_client.calls["release"]) == releases_after_first  # 未再次释放
        assert _log_count(test_db, data["order_no"], "CANCELLED") == 1

    def test_release_failure_then_compensated(self, order_helper, fake_client, test_db):
        """异常重试：释放库存失败 → 订单已取消未回补 → 恢复后下轮补偿释放（最终一致）。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 2}])
        _expire(test_db, data["order_no"], timedelta(minutes=-5))
        worker = OrderJobWorker(fake_client)
        fake_client.release_down = True

        # 第一轮：迁移 CANCELLED 成功但释放失败 → 整单未完成（不计入 processed）
        processed = worker.run_cancel_expired(NOW)
        assert processed == 0  # 释放未完成，下轮由补偿兜底
        assert _order_row(test_db, data["order_no"])[0] == "CANCELLED"
        assert _order_row(test_db, data["order_no"], "stock_released")[0] == 0  # 标记未释放
        assert len(fake_client.calls["release"]) == 2  # 迁移释放失败 + 补偿尝试失败

        # 第二轮（下游恢复）：补偿扫描命中（CANCELLED + 超时标记 + 未释放），幂等补释放
        fake_client.release_down = False
        processed2 = worker.run_cancel_expired(NOW)
        assert processed2 == 1
        assert _order_row(test_db, data["order_no"], "stock_released")[0] == 1
        assert len(fake_client.calls["release"]) == 3  # 前两轮失败 + 本轮补偿成功

        # 第三轮：一切完成，无任何动作（不再补偿）
        assert worker.run_cancel_expired(NOW) == 0
        assert len(fake_client.calls["release"]) == 3

    def test_wrong_status_skipped(self, order_helper, fake_client, test_db):
        """非 PENDING_PAYMENT 状态即使超时也不取消（状态机防御）。"""
        data = order_helper["create"]()
        order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
        _expire(test_db, data["order_no"], timedelta(minutes=-5))

        assert OrderJobWorker(fake_client).run_cancel_expired(NOW) == 0
        assert _order_row(test_db, data["order_no"])[0] == "PENDING_SHIPMENT"

    def test_batch_isolation(self, order_helper, fake_client, test_db):
        """多订单批处理：正常单全部处理，互相不干扰。"""
        worker = OrderJobWorker(fake_client)
        nos = []
        for _ in range(3):
            sku = order_helper["new_sku"]()
            data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
            _expire(test_db, data["order_no"], timedelta(minutes=-5))
            nos.append(data["order_no"])

        assert worker.run_cancel_expired(NOW) == 3
        for no in nos:
            assert _order_row(test_db, no)[0] == "CANCELLED"
            assert _log_count(test_db, no, "CANCELLED") == 1


# ============================================================
# 任务 2：自动确认收货（SHIPPED 超 7 天 → COMPLETED）
# ============================================================
class TestAutoConfirm:
    def _shipped_order(self, order_helper, test_db, days):
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
        order_helper["set_status"](data["order_no"], "SHIPPED")
        _shipped_at(test_db, data["order_no"], days)
        return data["order_no"]

    def test_normal_execution(self, order_helper, fake_client, test_db):
        """shipped_at 超 7 天 → COMPLETED + completed_at + 状态日志（operator=SYSTEM）。"""
        order_no = self._shipped_order(order_helper, test_db, days=8)

        processed = OrderJobWorker(fake_client).run_auto_confirm(NOW)

        assert processed == 1
        row = _order_row(test_db, order_no, "status, completed_at")
        assert row[0] == "COMPLETED" and row[1] is not None
        assert _log_count(test_db, order_no, "COMPLETED") == 1
        op = _rows(test_db,
                   "SELECT operator, remark FROM order_status_logs "
                   "WHERE order_id=(SELECT id FROM orders WHERE order_no=:no) "
                   "AND to_status='COMPLETED'", no=order_no)[0]
        assert op[0] == "SYSTEM" and op[1] == "超时未确认，系统自动确认"

    def test_not_due_untouched(self, order_helper, fake_client, test_db):
        """未满 7 天（6 天）：不处理。"""
        order_no = self._shipped_order(order_helper, test_db, days=6)

        assert OrderJobWorker(fake_client).run_auto_confirm(NOW) == 0
        assert _order_row(test_db, order_no)[0] == "SHIPPED"

    def test_repeat_execution_idempotent(self, order_helper, fake_client, test_db):
        """重复执行：不重复迁移、不重复写状态日志。"""
        order_no = self._shipped_order(order_helper, test_db, days=8)
        worker = OrderJobWorker(fake_client)

        assert worker.run_auto_confirm(NOW) == 1
        assert worker.run_auto_confirm(NOW) == 0
        assert _order_row(test_db, order_no)[0] == "COMPLETED"
        assert _log_count(test_db, order_no, "COMPLETED") == 1

    def test_wrong_status_skipped(self, order_helper, fake_client, test_db):
        """非 SHIPPED（如 PENDING_SHIPMENT）即使超 7 天也不确认。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
        order_helper["set_status"](data["order_no"], "PENDING_SHIPMENT")
        _shipped_at(test_db, data["order_no"], 8)

        assert OrderJobWorker(fake_client).run_auto_confirm(NOW) == 0
        assert _order_row(test_db, data["order_no"])[0] == "PENDING_SHIPMENT"


# ============================================================
# Scheduler：定时执行入口（可测：run_once 手动执行一轮）
# ============================================================
class TestScheduler:
    def test_run_once_matches_worker(self, order_helper, fake_client, test_db):
        """scheduler.run_once() 与 worker 行为一致（手动触发/定时共用入口）。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
        _expire(test_db, data["order_no"], timedelta(minutes=-5))
        scheduler = OrderJobScheduler(OrderJobWorker(fake_client), interval_seconds=1)

        result = scheduler.run_once(NOW)

        assert result == {"cancel_expired": 1, "auto_confirm": 0}
        assert _order_row(test_db, data["order_no"])[0] == "CANCELLED"

    def test_start_stop(self, order_helper, fake_client, test_db):
        """start()/stop() 生命周期：可启动、可停止（Event.wait 可中断）。"""
        scheduler = OrderJobScheduler(OrderJobWorker(fake_client), interval_seconds=1)
        scheduler.start()
        assert scheduler._thread is not None and scheduler._thread.is_alive()
        scheduler.stop()
        assert scheduler._thread is None or not scheduler._thread.is_alive()
        scheduler.stop()  # 重复 stop 安全


# ============================================================
# 手动触发 API（SYSTEM 专属；BUYER/MERCHANT 403）
# ============================================================
class TestJobApi:
    def test_system_trigger_cancel_expired(self, client, headers, system, order_helper,
                                           fake_client, test_db):
        """SYSTEM 手动触发任务 1：返回处理数，订单取消 + 库存回补。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
        _expire(test_db, data["order_no"], timedelta(minutes=-5))

        r = client.post("/api/v1/internal/orders/cancel-expired", headers=headers(system))
        assert r.status_code == 200
        assert r.json()["data"]["processed"] == 1
        assert _order_row(test_db, data["order_no"])[0] == "CANCELLED"
        assert (sku, data["order_no"], 1) in fake_client.calls["release"]

    def test_system_trigger_auto_confirm(self, client, headers, system, order_helper,
                                         fake_client, test_db):
        """SYSTEM 手动触发任务 2：SHIPPED 超 7 天 → COMPLETED。"""
        sku = order_helper["new_sku"]()
        data = order_helper["create"](items=[{"sku_id": sku, "quantity": 1}])
        order_helper["set_status"](data["order_no"], "SHIPPED")
        _shipped_at(test_db, data["order_no"], 8)

        r = client.post("/api/v1/internal/orders/auto-confirm", headers=headers(system))
        assert r.status_code == 200
        assert r.json()["data"]["processed"] == 1
        assert _order_row(test_db, data["order_no"])[0] == "COMPLETED"

    def test_buyer_forbidden(self, client, headers, buyer, order_helper, fake_client, test_db):
        """BUYER 不能调用任务接口（403，双收窄：无 order:cancel 权限 + roles=[SYSTEM]）。"""
        data = order_helper["create"]()
        _expire(test_db, data["order_no"], timedelta(minutes=-5))

        r = client.post("/api/v1/internal/orders/cancel-expired", headers=headers(buyer))
        assert r.status_code == 403
        r = client.post("/api/v1/internal/orders/auto-confirm", headers=headers(buyer))
        assert r.status_code == 403
        assert _order_row(test_db, data["order_no"])[0] == "PENDING_PAYMENT"  # 未被任务处理

    def test_merchant_forbidden(self, client, headers, merchant1, order_helper,
                                fake_client, test_db):
        """MERCHANT 不能调用任务接口（403）。"""
        data = order_helper["create"]()
        _expire(test_db, data["order_no"], timedelta(minutes=-5))

        r = client.post("/api/v1/internal/orders/cancel-expired", headers=headers(merchant1))
        assert r.status_code == 403
        r = client.post("/api/v1/internal/orders/auto-confirm", headers=headers(merchant1))
        assert r.status_code == 403

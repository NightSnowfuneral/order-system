"""订单状态机单元测试（纯领域逻辑，不依赖数据库）。

覆盖：合法迁移 / 非法迁移（含回退）/ 终态不可变 / 幂等重复迁移 /
      时间戳维护（paid_at / cancelled_at / completed_at）/ 状态日志写入。
"""
import pytest

from app.domain.constants import (
    CANCELLED,
    CLOSED,
    COMPLETED,
    OPERATOR_USER,
    PENDING_PAYMENT,
    PENDING_SHIPMENT,
    REFUNDING,
    SHIPPED,
)
from app.domain.order_state_machine import (
    ALLOWED_TRANSITIONS,
    OrderStateMachine,
    OrderStateMachineError,
)
from app.models.order import OrderStatusLog


class StubOrder:
    """最小订单桩（状态机测试不需要完整 ORM）。"""

    def __init__(self, status: str) -> None:
        self.id = 1
        self.status = status
        self.paid_at = None
        self.cancelled_at = None
        self.completed_at = None
        self.updated_at = None


class StubSession:
    """记录 session.add 的桩（不触发数据库）。"""

    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)


@pytest.fixture
def machine():
    return OrderStateMachine(StubSession())


def _transition(machine, order, to_status, **kw):
    return machine.transition(
        order, to_status, operator="u900001", operator_type=OPERATOR_USER, **kw
    )


def test_transition_map_covers_all_statuses():
    """状态机表完备：每个非终态都有迁移出口，终态为空集。"""
    assert set(ALLOWED_TRANSITIONS) == {
        PENDING_PAYMENT, PENDING_SHIPMENT, SHIPPED, COMPLETED, REFUNDING, CANCELLED, CLOSED,
    }
    assert ALLOWED_TRANSITIONS[PENDING_PAYMENT] == {PENDING_SHIPMENT, CANCELLED}
    assert ALLOWED_TRANSITIONS[PENDING_SHIPMENT] == {SHIPPED, REFUNDING}
    assert ALLOWED_TRANSITIONS[SHIPPED] == {COMPLETED, REFUNDING}
    assert ALLOWED_TRANSITIONS[COMPLETED] == {REFUNDING}
    assert ALLOWED_TRANSITIONS[REFUNDING] == {CLOSED}
    assert ALLOWED_TRANSITIONS[CANCELLED] == set()
    assert ALLOWED_TRANSITIONS[CLOSED] == set()


def test_legal_transition_writes_status_log(machine):
    order = StubOrder(PENDING_PAYMENT)
    _transition(machine, order, CANCELLED, remark="买家取消")

    assert order.status == CANCELLED
    assert len(machine.session.added) == 1
    log = machine.session.added[0]
    assert isinstance(log, OrderStatusLog)
    assert log.from_status == PENDING_PAYMENT
    assert log.to_status == CANCELLED
    assert log.operator == "u900001"
    assert log.operator_type == OPERATOR_USER
    assert log.remark == "买家取消"
    assert log.order_id == 1


def test_illegal_transition_raises(machine):
    """非法迁移：跳级 / 回退均被拒绝，状态不变。"""
    for current, target in [
        (PENDING_PAYMENT, COMPLETED),     # 跳级（未支付先完成）
        (SHIPPED, PENDING_PAYMENT),       # 回退（已发货回到待支付）
        (PENDING_PAYMENT, SHIPPED),       # 跳级（未发货先发）
        (COMPLETED, CANCELLED),           # 已完成不可取消
    ]:
        order = StubOrder(current)
        with pytest.raises(OrderStateMachineError):
            _transition(machine, order, target)
        assert order.status == current
        assert machine.session.added == []  # 非法迁移不写日志


def test_terminal_states_immutable(machine):
    """终态（CANCELLED / CLOSED）不可再迁移。"""
    for terminal in (CANCELLED, CLOSED):
        for target in (PENDING_PAYMENT, PENDING_SHIPMENT, SHIPPED, COMPLETED,
                       REFUNDING, CANCELLED, CLOSED):
            order = StubOrder(terminal)
            if target == terminal:
                # 幂等：同状态迁移直接返回
                assert _transition(machine, order, target) is order
            else:
                with pytest.raises(OrderStateMachineError):
                    _transition(machine, order, target)
            assert order.status == terminal


def test_idempotent_transition_no_duplicate_log(machine):
    """重复迁移（目标==当前）：幂等返回，不重复写状态日志。"""
    order = StubOrder(PENDING_PAYMENT)
    result = _transition(machine, order, PENDING_PAYMENT)
    assert result is order
    assert machine.session.added == []


def test_timestamps_maintained(machine):
    """时间戳维护：→PENDING_SHIPMENT 记 paid_at，→CANCELLED 记 cancelled_at，
    →COMPLETED 记 completed_at。"""
    # 支付回调
    order = StubOrder(PENDING_PAYMENT)
    _transition(machine, order, PENDING_SHIPMENT)
    assert order.paid_at is not None and order.cancelled_at is None

    # 取消
    order = StubOrder(PENDING_PAYMENT)
    _transition(machine, order, CANCELLED)
    assert order.cancelled_at is not None and order.paid_at is None

    # 确认收货
    order = StubOrder(SHIPPED)
    _transition(machine, order, COMPLETED)
    assert order.completed_at is not None

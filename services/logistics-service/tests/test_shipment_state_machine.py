"""物流单状态机单元测试（无 DB，纯领域逻辑）。"""
import pytest

from app.domain.constants import CREATED, DELIVERED, IN_TRANSIT, SHIPPED
from app.domain.shipment_state_machine import (
    ALLOWED_TRANSITIONS,
    ShipmentStateMachine,
    ShipmentStateMachineError,
)


class _FakeShipment:
    """最小物流单替身（状态机只读写 status/updated_at）。"""

    def __init__(self, status=SHIPPED) -> None:
        self.status = status
        self.updated_at = None


@pytest.fixture()
def machine():
    return ShipmentStateMachine()


@pytest.mark.parametrize(
    "start, target",
    [
        (CREATED, SHIPPED),
        (SHIPPED, IN_TRANSIT),
        (SHIPPED, DELIVERED),
        (IN_TRANSIT, DELIVERED),
    ],
)
def test_legal_transitions(machine, start, target):
    s = _FakeShipment(start)
    out = machine.transition(s, target)
    assert s.status == target
    assert out is s
    assert s.updated_at is not None  # 迁移更新 updated_at


@pytest.mark.parametrize(
    "start, target",
    [
        (SHIPPED, CREATED),   # 回退
        (IN_TRANSIT, SHIPPED),
        (DELIVERED, IN_TRANSIT),
        (DELIVERED, SHIPPED),
        (CREATED, IN_TRANSIT),
        (CREATED, DELIVERED),
        (IN_TRANSIT, CREATED),
    ],
)
def test_illegal_transitions_raise(machine, start, target):
    s = _FakeShipment(start)
    with pytest.raises(ShipmentStateMachineError):
        machine.transition(s, target)
    assert s.status == start  # 迁移失败不改变状态


def test_idempotent_same_status(machine):
    """重复同步（目标 == 当前）幂等返回，不更新 updated_at。"""
    s = _FakeShipment(IN_TRANSIT)
    machine.transition(s, DELIVERED)
    first_updated = s.updated_at
    out = machine.transition(s, DELIVERED)
    assert out is s
    assert s.status == DELIVERED
    assert s.updated_at == first_updated  # 幂等不重复写


def test_delivered_is_terminal(machine):
    s = _FakeShipment(DELIVERED)
    assert ALLOWED_TRANSITIONS[DELIVERED] == set()
    with pytest.raises(ShipmentStateMachineError):
        machine.transition(s, IN_TRANSIT)
    with pytest.raises(ShipmentStateMachineError):
        machine.transition(s, SHIPPED)

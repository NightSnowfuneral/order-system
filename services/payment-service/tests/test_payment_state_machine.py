"""支付状态机单元测试（纯领域逻辑，不依赖数据库）。

覆盖：合法迁移（PENDING→SUCCESS/FAILED、SUCCESS→REFUNDED）/ 终态不可变 /
      幂等（同状态迁移直接返回）/ paid_at/refunded_at 时间戳维护（仅首次）。
F09（C-7 售后）：SUCCESS 增加 REFUNDED 出口（退款），REFUNDED 为终态。
"""
import pytest

from app.domain.constants import FAILED, PENDING, REFUNDED, SUCCESS
from app.domain.payment_state_machine import (
    ALLOWED_TRANSITIONS,
    PaymentStateMachine,
    PaymentStateMachineError,
)


class StubPayment:
    """最小支付桩（状态机测试不需要完整 ORM）。"""

    def __init__(self, status: str) -> None:
        self.payment_no = "PAYTEST001"
        self.status = status
        self.paid_at = None
        self.refunded_at = None


def test_transition_map_covers_all_statuses():
    """迁移表完备：PENDING 有成功/失败出口，SUCCESS 可退款，终态为空集。"""
    assert set(ALLOWED_TRANSITIONS) == {PENDING, SUCCESS, FAILED, REFUNDED}
    assert ALLOWED_TRANSITIONS[PENDING] == {SUCCESS, FAILED}
    assert ALLOWED_TRANSITIONS[SUCCESS] == {REFUNDED}
    assert ALLOWED_TRANSITIONS[FAILED] == set()
    assert ALLOWED_TRANSITIONS[REFUNDED] == set()


def test_legal_transitions():
    """PENDING → SUCCESS / PENDING → FAILED 合法，且成功记录 paid_at。"""
    p = StubPayment(PENDING)
    PaymentStateMachine(p).transition(SUCCESS)
    assert p.status == SUCCESS and p.paid_at is not None

    p = StubPayment(PENDING)
    PaymentStateMachine(p).transition(FAILED)
    assert p.status == FAILED and p.paid_at is None  # 失败不记支付时间


def test_refund_transition():
    """F09：SUCCESS → REFUNDED 合法，且首次退款记录 refunded_at。"""
    p = StubPayment(SUCCESS)
    p.paid_at = "2026-08-21T00:00:00"
    PaymentStateMachine(p).transition(REFUNDED)
    assert p.status == REFUNDED
    assert p.refunded_at is not None


def test_terminal_states_immutable():
    """终态不可迁移：已失败不可改成功/退款，已退款不可再迁移。"""
    for terminal, target in [
        (SUCCESS, FAILED), (SUCCESS, PENDING),     # 未退成功单仅可退款，不可改回
        (FAILED, SUCCESS), (FAILED, PENDING), (FAILED, REFUNDED),
        (REFUNDED, SUCCESS), (REFUNDED, FAILED), (REFUNDED, PENDING),
    ]:
        p = StubPayment(terminal)
        with pytest.raises(PaymentStateMachineError):
            PaymentStateMachine(p).transition(target)
        assert p.status == terminal


def test_idempotent_transition():
    """幂等：目标==当前状态直接返回，不重复更新时间戳。"""
    p = StubPayment(PENDING)
    machine = PaymentStateMachine(p)
    assert machine.transition(PENDING) is p
    assert p.status == PENDING and p.paid_at is None

    p = StubPayment(SUCCESS)
    p.paid_at = "2026-08-21T00:00:00"
    assert PaymentStateMachine(p).transition(SUCCESS) is p
    assert p.paid_at == "2026-08-21T00:00:00"  # 幂等不覆盖

    p = StubPayment(REFUNDED)
    p.refunded_at = "2026-08-21T00:00:00"
    assert PaymentStateMachine(p).transition(REFUNDED) is p
    assert p.refunded_at == "2026-08-21T00:00:00"  # 幂等不覆盖

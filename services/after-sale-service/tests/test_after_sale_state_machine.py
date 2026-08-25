"""售后状态机测试（F09）：合法流转 / 非法流转 / 幂等。"""
import pytest

from app.domain.after_sale_state_machine import (
    ALLOWED_TRANSITIONS,
    AfterSaleStateMachine,
    AfterSaleStateMachineError,
)
from app.domain.constants import (
    COMPLETED,
    PENDING_REVIEW,
    REFUNDING,
    REVIEW_PASSED,
    REVIEW_REJECTED,
    RETURN_SHIPPED,
)


class _FakeAfterSale:
    def __init__(self, status: str) -> None:
        self.status = status


@pytest.mark.parametrize("path", [
    # 仅退款：申请 → 审核通过 → 退款中 → 完成
    [PENDING_REVIEW, REVIEW_PASSED, REFUNDING, COMPLETED],
    # 退货退款：申请 → 审核通过 → 买家发货 → 退款中 → 完成
    [PENDING_REVIEW, REVIEW_PASSED, RETURN_SHIPPED, REFUNDING, COMPLETED],
    # 驳回（终态）
    [PENDING_REVIEW, REVIEW_REJECTED],
])
def test_legal_transitions(path):
    """合法流转路径：逐步迁移不抛错，终态后无出口。"""
    sale = _FakeAfterSale(path[0])
    machine = AfterSaleStateMachine(sale)
    for to_status in path[1:]:
        machine.transition(to_status)
    assert sale.status == path[-1]


def test_idempotent_same_target():
    """目标 == 当前：幂等直接返回（重复审核/重复通知不重复处理）。"""
    sale = _FakeAfterSale(REFUNDING)
    AfterSaleStateMachine(sale).transition(REFUNDING)
    assert sale.status == REFUNDING


@pytest.mark.parametrize("from_status,to_status", [
    # 非法流转：越过审核直接退款
    (PENDING_REVIEW, REFUNDING),
    (PENDING_REVIEW, RETURN_SHIPPED),
    (PENDING_REVIEW, COMPLETED),
    # 驳回是终态：不可再迁移
    (REVIEW_REJECTED, REVIEW_PASSED),
    (REVIEW_REJECTED, REFUNDING),
    (REVIEW_REJECTED, COMPLETED),
    # 未审核通过不可填物流
    (PENDING_REVIEW, RETURN_SHIPPED),
    # 未收货不可退款
    (RETURN_SHIPPED, COMPLETED),
    # 完成是终态
    (COMPLETED, REFUNDING),
    (COMPLETED, REVIEW_PASSED),
])
def test_illegal_transitions(from_status, to_status):
    """非法状态流转：一律抛 AfterSaleStateMachineError。"""
    with pytest.raises(AfterSaleStateMachineError):
        AfterSaleStateMachine(_FakeAfterSale(from_status)).transition(to_status)


def test_all_transitions_covered():
    """迁移表完整性：每个状态都有定义（含终态空集合）。"""
    for status in (PENDING_REVIEW, REVIEW_PASSED, REVIEW_REJECTED,
                   RETURN_SHIPPED, REFUNDING, COMPLETED):
        assert status in ALLOWED_TRANSITIONS

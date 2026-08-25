"""售后状态机：PENDING_REVIEW → … → COMPLETED（终态）。

迁移表（需求 5.5 + C-7 设计定案）：
- PENDING_REVIEW → REVIEW_PASSED / REVIEW_REJECTED（商家审核，拒绝为终态）
- REVIEW_PASSED → REFUNDING（仅退款：审核通过即进入退款执行）
- REVIEW_PASSED → RETURN_SHIPPED（退货退款：买家填写退货物流）
- RETURN_SHIPPED → REFUNDING（商家确认收到退货）
- REFUNDING → COMPLETED（退款成功，终态）

幂等语义（重复审核/重复收货/退款重试核心）：
- 目标 == 当前状态：直接返回（应用层据此跳过重复处理，不重复写日志/不重复发事件）
- 终态（REVIEW_REJECTED / COMPLETED）不可再迁移
"""
from app.domain.constants import (
    COMPLETED,
    PENDING_REVIEW,
    REFUNDING,
    REVIEW_PASSED,
    REVIEW_REJECTED,
    RETURN_SHIPPED,
)

# 迁移表：状态 → 合法目标状态
ALLOWED_TRANSITIONS = {
    PENDING_REVIEW: {REVIEW_PASSED, REVIEW_REJECTED},
    REVIEW_PASSED: {REFUNDING, RETURN_SHIPPED},
    RETURN_SHIPPED: {REFUNDING},
    REFUNDING: {COMPLETED},
    COMPLETED: set(),
    REVIEW_REJECTED: set(),
}


class AfterSaleStateMachineError(ValueError):
    """非法售后状态迁移。"""


class AfterSaleStateMachine:
    """售后状态机（每次迁移由应用层写 AfterSaleLog，本类只负责合法性）。"""

    def __init__(self, after_sale) -> None:
        self.after_sale = after_sale

    def transition(self, to_status: str):
        """迁移到目标状态（幂等：目标==当前直接返回；非法/终态迁移抛错）。"""
        if self.after_sale.status == to_status:
            return self.after_sale  # 幂等：重复审核/重复通知不重复处理
        allowed = ALLOWED_TRANSITIONS.get(self.after_sale.status)
        if allowed is None or to_status not in allowed:
            raise AfterSaleStateMachineError(
                f"非法售后状态迁移: {self.after_sale.status} → {to_status}"
            )
        self.after_sale.status = to_status
        return self.after_sale

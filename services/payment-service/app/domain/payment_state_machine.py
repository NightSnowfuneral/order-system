"""支付状态机：PENDING → SUCCESS / FAILED；SUCCESS → REFUNDED（F09）。

幂等语义（需求 5.4 回调幂等核心 + F09 退款幂等）：
- 目标 == 当前状态：直接返回（不重复更新时间戳、不重复发事件）—— 由应用层据此跳过事件写入；
- PENDING → SUCCESS / FAILED；终态 FAILED 不可迁移；
- SUCCESS → REFUNDED（全额退款）：仅退款场景合法出口，REFUNDED 为终态不可再迁移。

支付无状态日志表，回调流水记录在 payment_callbacks（callback_id 唯一去重）。
"""
from shared.db import utcnow

from app.domain.constants import FAILED, PENDING, REFUNDED, SUCCESS

# 迁移表：PENDING 可成功可失败；FAILED 终态无出口；SUCCESS 仅可退款（F09）
ALLOWED_TRANSITIONS = {
    PENDING: {SUCCESS, FAILED},
    SUCCESS: {REFUNDED},
    FAILED: set(),
    REFUNDED: set(),
}


class PaymentStateMachineError(ValueError):
    """非法支付状态迁移。"""


class PaymentStateMachine:
    """支付状态机（模拟支付，无日志表——回调流水由 PaymentCallback 表记录）。"""

    def __init__(self, payment) -> None:
        self.payment = payment

    def transition(self, to_status: str):
        """迁移到目标状态（幂等：目标==当前直接返回；终态不可变抛错）。"""
        if self.payment.status == to_status:
            return self.payment  # 幂等：重复回调/重复通知不重复处理
        allowed = ALLOWED_TRANSITIONS.get(self.payment.status)
        if allowed is None or to_status not in allowed:
            raise PaymentStateMachineError(
                f"非法支付状态迁移: {self.payment.status} → {to_status}"
            )
        self.payment.status = to_status
        if to_status == SUCCESS and self.payment.paid_at is None:
            self.payment.paid_at = utcnow()
        if to_status == REFUNDED and self.payment.refunded_at is None:
            self.payment.refunded_at = utcnow()
        return self.payment

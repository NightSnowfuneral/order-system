"""订单状态机（docs/order-flow.md 的唯一实现）。

约束（阶段需求 5.3 强制）：
- 所有订单状态变更必须通过 OrderStateMachine.transition() 完成，
  禁止任何 Controller / Application 直接修改 order.status
- 每次迁移与状态日志（order_status_logs）在**同一个事务**中写入，
  commit 由请求级事务边界（get_db）统一完成
- 终态（CANCELLED / CLOSED）不可再迁移；重复迁移（目标==当前）幂等返回
- 非法迁移抛 OrderStateMachineError（API 层映射为 40900 状态冲突）

时间戳维护：→PENDING_SHIPMENT 记 paid_at（支付回调），→SHIPPED 记
shipped_at（发货），→CANCELLED 记 cancelled_at，→COMPLETED 记 completed_at。
"""
from sqlalchemy.orm import Session

from app.domain.constants import (
    CANCELLED,
    CLOSED,
    COMPLETED,
    PENDING_PAYMENT,
    PENDING_SHIPMENT,
    REFUNDING,
    SHIPPED,
)
from app.models.order import Order, OrderStatusLog
from shared.db import utcnow


class OrderStateMachineError(ValueError):
    """非法状态迁移（领域规则违反）。"""


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    # 待支付 → 待发货（支付成功回调）/ 已取消（买家取消或超时取消）
    PENDING_PAYMENT: {PENDING_SHIPMENT, CANCELLED},
    # 待发货 → 已发货（商家发货）/ 退款中（售后）
    PENDING_SHIPMENT: {SHIPPED, REFUNDING},
    # 已发货 → 已完成（买家确认或 SYSTEM 自动确认）/ 退款中（售后）
    SHIPPED: {COMPLETED, REFUNDING},
    # 已完成 → 退款中（售后）
    COMPLETED: {REFUNDING},
    # 退款中 → 已关闭（退款完成）
    REFUNDING: {CLOSED},
    # 终态：不可再迁移
    CANCELLED: set(),
    CLOSED: set(),
}


class OrderStateMachine:
    """状态迁移唯一入口：校验合法性 → 更新状态 → 维护时间戳 → 写状态日志。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def transition(
        self,
        order: Order,
        to_status: str,
        *,
        operator: str,
        operator_type: str,
        remark: str | None = None,
    ) -> Order:
        """执行一次状态迁移（幂等）：返回迁移后的订单对象。"""
        if order.status == to_status:
            return order  # 幂等：重复迁移直接返回，不重复写日志
        if to_status not in ALLOWED_TRANSITIONS.get(order.status, set()):
            raise OrderStateMachineError(
                f"非法订单状态迁移: {order.status} → {to_status}"
            )

        from_status = order.status
        order.status = to_status
        order.updated_at = utcnow()
        self._touch_timestamps(order, to_status)
        self.session.add(OrderStatusLog(
            order_id=order.id,
            from_status=from_status,
            to_status=to_status,
            operator=operator,
            operator_type=operator_type,
            remark=remark,
        ))
        return order

    @staticmethod
    def _touch_timestamps(order: Order, to_status: str) -> None:
        """状态相关时间戳（与 DB 列一致：paid_at / shipped_at / cancelled_at / completed_at）。"""
        now = utcnow()
        if to_status == PENDING_SHIPMENT and order.paid_at is None:
            order.paid_at = now
        elif to_status == SHIPPED and order.shipped_at is None:
            order.shipped_at = now
        elif to_status == CANCELLED:
            order.cancelled_at = now
        elif to_status == COMPLETED:
            order.completed_at = now

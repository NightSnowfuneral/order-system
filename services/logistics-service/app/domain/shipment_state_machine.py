"""物流单状态机（docs/logistics-flow.md 的唯一实现）。

约束（需求 5.5 发货 / 物流状态同步）：
- 创建物流单即 SHIPPED（发货动作）；SYSTEM 通过 sync 推进 IN_TRANSIT / DELIVERED
- 重复同步（目标 == 当前）幂等返回；回退（DELIVERED → IN_TRANSIT）非法
- 非法迁移抛 ShipmentStateMachineError（API 层映射 40900）
"""
from app.domain.constants import CREATED, DELIVERED, IN_TRANSIT, SHIPPED


class ShipmentStateMachineError(ValueError):
    """非法物流状态迁移。"""


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    CREATED: {SHIPPED},
    SHIPPED: {IN_TRANSIT, DELIVERED},
    IN_TRANSIT: {DELIVERED},
    DELIVERED: set(),  # 终态：已送达不可回退
}


class ShipmentStateMachine:
    """物流状态迁移唯一入口（校验合法性 → 更新状态；不写额外日志表）。"""

    def transition(self, shipment, to_status: str) -> object:
        """执行一次状态迁移（幂等）：返回迁移后的物流单对象。"""
        if shipment.status == to_status:
            return shipment  # 幂等：重复同步直接返回
        if to_status not in ALLOWED_TRANSITIONS.get(shipment.status, set()):
            raise ShipmentStateMachineError(
                f"非法物流状态迁移: {shipment.status} → {to_status}"
            )
        from app.domain.constants import utcnow

        shipment.status = to_status
        shipment.updated_at = utcnow()
        return shipment

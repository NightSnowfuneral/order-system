"""物流域常量（logistics_db）：物流单状态 / 物流单号生成。

状态机（与 docs/logistics-flow.md 一致）：
CREATED（预留）→ SHIPPED（创建即已发货）→ IN_TRANSIT → DELIVERED
SYSTEM 通过 logistics:sync 模拟第三方物流回传推进 IN_TRANSIT / DELIVERED。
"""
import uuid

from shared.db import utcnow

# 物流单状态
CREATED = "CREATED"          # 已创建（预留，暂不对外使用）
SHIPPED = "SHIPPED"          # 已发货（创建物流单即发货）
IN_TRANSIT = "IN_TRANSIT"    # 运输中
DELIVERED = "DELIVERED"      # 已送达
SHIPMENT_STATUSES = (CREATED, SHIPPED, IN_TRANSIT, DELIVERED)

# 物流状态同步（SYSTEM logistics:sync）允许推进到的目标状态
SYNC_TARGETS = (IN_TRANSIT, DELIVERED)


def new_shipment_no() -> str:
    """物流单业务号：LS + 时间戳 + 随机段（唯一，与订单号生成模式一致）。"""
    return f"LS{utcnow():%Y%m%d%H%M%S}{uuid.uuid4().hex[:8].upper()}"
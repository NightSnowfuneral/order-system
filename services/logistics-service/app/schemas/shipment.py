"""物流模块 Pydantic v2 Schema。

- 发货（内部创建）：order-service 发货时以 SYSTEM 身份调用（logistics:create）
- 查询：BUYER 查自己的物流（logistics:view_self）；SYSTEM 内部查询（logistics:view）
- 同步：SYSTEM 模拟第三方物流回传状态（logistics:sync）
"""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


# ---------------- 请求 ----------------
class ShipmentCreateRequest(BaseModel):
    """创建物流单（发货）：order-service 内部端点调用。"""

    order_no: str = Field(min_length=1, max_length=64, description="订单号")
    carrier: str = Field(min_length=1, max_length=64, description="物流公司")
    tracking_no: str = Field(min_length=1, max_length=64, description="运单号")
    merchant_id: int = Field(gt=0, description="订单归属商家（防御校验）")


class ShipmentSyncRequest(BaseModel):
    """物流状态同步（SYSTEM 模拟第三方回传）：仅允许推进 IN_TRANSIT / DELIVERED。"""

    status: str = Field(pattern="^(IN_TRANSIT|DELIVERED)$", description="目标物流状态")


# ---------------- 响应 ----------------
class ShipmentOut(BaseModel):
    """物流单响应（BUYER 查询 / 内部查询 / 订单详情聚合共用）。"""

    model_config = ConfigDict(from_attributes=True)

    shipment_no: str
    order_no: str
    company: str
    tracking_no: str
    status: str
    shipped_at: datetime | None
    created_at: datetime


class ShipmentCreateOut(BaseModel):
    """创建物流单响应：processed=False 表示已存在（发货幂等）。"""

    shipment_no: str
    order_no: str
    company: str
    tracking_no: str
    status: str
    shipped_at: datetime | None
    processed: bool

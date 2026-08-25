"""订单模块 Pydantic v2 Schema。

金额约定：计算/存储一律 Decimal（DB DECIMAL(10,2)），响应序列化为字符串
（避免 float 精度丢失，与 product-service 一致）。
"""
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_serializer


# ---------------- 请求 ----------------
class OrderItemRequest(BaseModel):
    """下单明细：一个 SKU。"""

    sku_id: int = Field(gt=0, description="SKU id")
    quantity: int = Field(ge=1, le=999, description="购买数量")


class ShipRequest(BaseModel):
    """发货请求（需求 5.5）：商家填写物流公司与物流单号。"""

    carrier: str = Field(min_length=1, max_length=64, description="物流公司")
    tracking_no: str = Field(min_length=1, max_length=64, description="物流单号")


class OrderCreateRequest(BaseModel):
    """创建订单请求（client_request_id 为幂等键，重复提交返回原订单）。"""

    client_request_id: str = Field(min_length=1, max_length=64, description="客户端幂等键（唯一）")
    items: list[OrderItemRequest] = Field(
        min_length=1, max_length=50, description="下单明细（SKU 不可重复）"
    )
    receiver_name: str = Field(min_length=1, max_length=64, description="收货人")
    receiver_phone: str = Field(min_length=5, max_length=32, description="收货电话")
    receiver_address: str = Field(min_length=1, max_length=255, description="收货地址")
    remark: str | None = Field(default=None, max_length=255, description="买家备注")


# ---------------- 响应 ----------------
class OrderItemOut(BaseModel):
    """订单明细（商品快照：下单时名称/价格）。"""

    model_config = ConfigDict(from_attributes=True)

    item_no: str
    sku_id: int
    sku_name: str
    sku_price: Decimal
    quantity: int
    subtotal: Decimal

    @field_serializer("sku_price", "subtotal")
    def _ser_amount(self, v: Decimal) -> str:
        return str(v)


class OrderOut(BaseModel):
    """订单响应（列表项，不含明细）。"""

    model_config = ConfigDict(from_attributes=True)

    order_no: str
    status: str
    merchant_id: int | None = None  # 订单归属商户（创建时从商品/SKU 业务数据确定）
    total_amount: Decimal
    freight_amount: Decimal
    receiver_name: str
    receiver_phone: str
    receiver_address: str
    created_at: datetime
    expire_at: datetime | None
    shipped_at: datetime | None = None  # 发货时间（发货后记录，需求 5.5）
    item_count: int = 0

    @field_serializer("total_amount", "freight_amount")
    def _ser_amount(self, v: Decimal) -> str:
        return str(v)


class ShipmentOut(BaseModel):
    """物流信息（订单详情聚合 logistics-service，未发货为 None）。"""

    shipment_no: str
    order_no: str
    company: str
    tracking_no: str
    status: str
    shipped_at: datetime | None = None


class OrderStatusLogOut(BaseModel):
    """状态流转日志。"""

    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    operator: str
    operator_type: str
    remark: str | None
    created_at: datetime


class OrderDetailOut(OrderOut):
    """订单详情：明细 + 状态流转日志 + 物流信息（需求 5.5：订单查询可见物流）。"""

    items: list[OrderItemOut] = Field(default_factory=list)
    status_logs: list[OrderStatusLogOut] = Field(default_factory=list)
    shipment: ShipmentOut | None = None  # 物流信息（未发货为 null）


class OrderPageOut(BaseModel):
    """订单分页查询响应。"""

    items: list[OrderOut] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class OrderActionOut(BaseModel):
    """订单操作（取消/发货/确认）响应：返回订单号与当前状态。"""

    order_no: str
    status: str

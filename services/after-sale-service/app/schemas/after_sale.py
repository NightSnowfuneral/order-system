"""售后模块 Pydantic v2 Schema（需求 5.5 F09）。

金额约定（与 order/payment-service 一致）：Decimal / DECIMAL(10,2)，响应序列化为字符串。
"""
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator


# ---------------- 请求 ----------------
class AfterSaleItemRequest(BaseModel):
    """售后明细项（退货退款按 order_item 维度；部分退货按明细维度允许）。"""

    order_item_no: str = Field(min_length=1, max_length=64, description="订单明细号")
    quantity: int = Field(gt=0, le=100000, description="退货数量（≤ 订单明细数量）")


class AfterSaleCreateRequest(BaseModel):
    """售后申请：仅退款=整单（不含明细）；退货退款=明细+数量（部分退货按明细允许）。"""

    order_no: str = Field(min_length=1, max_length=64, description="订单号")
    type: str = Field(min_length=1, max_length=32, description="REFUND_ONLY / RETURN_REFUND")
    reason: str = Field(min_length=1, max_length=255, description="申请原因")
    items: list[AfterSaleItemRequest] = Field(
        default_factory=list, max_length=50,
        description="退货退款明细（仅退款时忽略，自动取整单快照）",
    )

    @field_validator("type")
    @classmethod
    def _type_legal(cls, v: str) -> str:
        if v not in ("REFUND_ONLY", "RETURN_REFUND"):
            raise ValueError("售后类型必须为 REFUND_ONLY / RETURN_REFUND")
        return v


class ReviewRequest(BaseModel):
    """商家审核：approve=true 通过（仅退款立即进入退款）；false 驳回（须填原因）。"""

    approve: bool = Field(description="是否同意")
    reason: str = Field(default="", max_length=255, description="驳回原因（approve=false 必填）")


class ReturnShipRequest(BaseModel):
    """买家填写退货物流（退货退款，审核通过后填写）。"""

    company: str = Field(min_length=1, max_length=64, description="物流公司")
    tracking_no: str = Field(min_length=1, max_length=64, description="物流单号")


# ---------------- 响应 ----------------
class AfterSaleItemOut(BaseModel):
    """售后明细响应。"""

    model_config = ConfigDict(from_attributes=True)

    order_item_no: str
    sku_id: int
    quantity: int
    unit_price: Decimal
    refund_amount: Decimal

    @field_serializer("unit_price", "refund_amount")
    def _ser_amounts(self, v: Decimal) -> str:
        return str(v)


class AfterSaleOut(BaseModel):
    """售后单响应（买家/商家视角）。"""

    model_config = ConfigDict(from_attributes=True)

    after_sale_no: str
    order_no: str
    user_id: int
    merchant_id: int
    type: str
    reason: str
    refund_amount: Decimal
    status: str
    refund_payment_no: str | None
    rejected_reason: str | None
    return_company: str | None
    return_tracking_no: str | None
    return_shipped_at: datetime | None
    completed_at: datetime | None
    created_at: datetime

    @field_serializer("refund_amount")
    def _ser_amount(self, v: Decimal) -> str:
        return str(v)


class AfterSaleDetailOut(AfterSaleOut):
    """售后单详情（含明细与状态日志）。"""

    items: list[AfterSaleItemOut]
    logs: list["AfterSaleLogOut"]


class AfterSaleLogOut(BaseModel):
    """售后状态流转记录。"""

    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    operator: str
    operator_type: str
    remark: str | None
    created_at: datetime


class AfterSalePageOut(BaseModel):
    items: list[AfterSaleOut]
    total: int
    page: int
    page_size: int

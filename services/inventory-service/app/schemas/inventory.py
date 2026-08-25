"""库存域请求/响应模型（Pydantic v2）。"""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.constants import assert_delta_not_zero


# ---------------- 请求 ----------------
class ReserveRequest(BaseModel):
    """库存预占请求（内部）：order_no 为幂等键组成部分（order_no+sku_id+occupy）。"""

    order_no: str = Field(min_length=1, max_length=64, description="订单号（幂等键组成部分）")
    quantity: int = Field(gt=0, le=100000, description="预占数量")


class ReleaseRequest(BaseModel):
    """库存释放请求（内部）：取消/超时释放。"""

    order_no: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=100000, description="释放数量")


class ConfirmRequest(BaseModel):
    """库存确认扣减请求（内部）：发货确认。"""

    order_no: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=100000, description="确认扣减数量")


class AdjustRequest(BaseModel):
    """库存盘点调整请求（商家高权限）：delta 可为正负，调整后 available 不得为负。"""

    delta: int = Field(description="调整量（正=入库，负=出库/损耗）")
    remark: str | None = Field(default=None, max_length=255, description="调整原因")

    @field_validator("delta")
    @classmethod
    def _delta_not_zero(cls, v: int) -> int:
        assert_delta_not_zero(v)
        return v


class RefundRequest(BaseModel):
    """售后退货回补请求（消费者内部调用，F09）：after_sale_no 为幂等键组成部分。"""

    after_sale_no: str = Field(min_length=1, max_length=64, description="售后单号（幂等键组成部分）")
    order_no: str = Field(min_length=1, max_length=64, description="订单号（审计）")
    quantity: int = Field(gt=0, le=100000, description="回补数量")


# ---------------- 响应 ----------------
class InventoryOut(BaseModel):
    """库存行（商家/SYSTEM 视角）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku_id: int
    sku_no: str
    merchant_id: int
    available: int
    locked: int
    sold: int
    version: int
    updated_at: datetime


class InventoryPageOut(BaseModel):
    items: list[InventoryOut]
    total: int
    page: int
    page_size: int


class ReservationOut(BaseModel):
    """预占/释放/确认操作结果：预占记录 + 操作后库存快照。"""

    order_no: str
    sku_id: int
    quantity: int
    status: str  # RESERVED / CONFIRMED / RELEASED
    available: int
    locked: int
    sold: int


class RefundOut(BaseModel):
    """售后退货回补结果（F09）：操作后库存快照。"""

    after_sale_no: str
    order_no: str
    sku_id: int
    quantity: int
    available: int
    locked: int
    sold: int


class InventoryLogOut(BaseModel):
    """库存流水（审计追溯）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku_id: int
    sku_no: str
    op_type: str
    quantity: int
    before_available: int
    after_available: int
    before_locked: int
    after_locked: int
    before_sold: int
    after_sold: int
    biz_no: str | None
    operator: str
    remark: str | None
    created_at: datetime


class InventoryLogPageOut(BaseModel):
    items: list[InventoryLogOut]
    total: int
    page: int
    page_size: int

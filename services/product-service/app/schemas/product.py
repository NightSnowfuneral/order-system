"""商品模块 Pydantic v2 Schema。

金额约定：请求用 Decimal 校验（禁止 float），响应统一序列化为字符串（避免精度丢失）。
"""
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator


# ---------------- 请求 ----------------
class SkuCreate(BaseModel):
    """创建 SPU 时的单个 SKU 输入。"""

    name: str = Field(min_length=1, max_length=128, description="SKU 名称")
    sale_attrs: dict[str, Any] | None = Field(default=None, description="销售属性，如 {color: 红, size: L}")
    price: Decimal = Field(gt=0, decimal_places=2, description="售价（元）")
    sku_no: str | None = Field(default=None, max_length=32, description="SKU 编号（缺省自动生成）")


class SpuCreate(BaseModel):
    """创建 SPU + 多个 SKU。"""

    name: str = Field(min_length=1, max_length=128, description="商品名称")
    category_id: int = Field(gt=0, description="分类 id")
    skus: list[SkuCreate] = Field(min_length=1, max_length=100, description="SKU 列表（至少 1 个）")
    spu_no: str | None = Field(default=None, max_length=32, description="SPU 编号（缺省自动生成）")

    @field_validator("skus")
    @classmethod
    def _validate_skus(cls, skus: list[SkuCreate]) -> list[SkuCreate]:
        from app.domain.constants import assert_sale_attrs_unique

        assert_sale_attrs_unique(skus)  # 领域规则：销售属性组合唯一
        return skus


# ---------------- 响应 ----------------
class SkuOut(BaseModel):
    """SKU 响应（金额序列化为字符串）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku_no: str
    spu_id: int
    name: str
    sale_attrs: dict[str, Any] | None
    price: Decimal
    status: str

    @field_serializer("price")
    def _ser_price(self, v: Decimal) -> str:
        return str(v)  # "99.00" —— 避免 float 精度丢失


class SpuOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    spu_no: str
    merchant_id: int
    category_id: int
    name: str
    status: str


class SpuDetailOut(SpuOut):
    """商品详情：SPU + 关联 SKU。"""

    skus: list[SkuOut] = Field(default_factory=list)


class ProductPageOut(BaseModel):
    """分页查询响应。"""

    items: list[SpuOut] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class SkuInternalOut(BaseModel):
    """内部接口响应：SKU + 所属 SPU 快照（order-service 下单校验与商品快照来源）。"""

    sku_id: int
    sku_no: str
    sku_name: str
    sku_price: Decimal
    sku_status: str
    spu_id: int
    spu_name: str
    spu_status: str
    merchant_id: int

    @field_serializer("sku_price")
    def _ser_price(self, v: Decimal) -> str:
        return str(v)  # "99.00" —— 金额一律字符串序列化


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    parent_id: int | None
    sort: int
    status: str

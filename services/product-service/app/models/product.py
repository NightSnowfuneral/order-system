"""商品域模型（product_db）：分类 / SPU / SKU。

设计说明：
- spu.merchant_id 逻辑引用 gateway.users.id（跨库不建外键）
- 金额一律 DECIMAL(10,2)，禁止 float
- 时间统一 UTC（shared.db.TimestampMixin）
"""
from sqlalchemy import BigInteger, DECIMAL, ForeignKey, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class Category(TimestampMixin, Base):
    """商品分类（支持一级层级）。"""

    __tablename__ = "category"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("category.id"), nullable=True, comment="父分类，NULL 为一级"
    )
    sort: Mapped[int] = mapped_column(default=0, comment="排序值")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")


class Spu(TimestampMixin, Base):
    """商品（SPU：标准产品单元）。"""

    __tablename__ = "spu"
    __table_args__ = (
        Index("idx_spu_merchant_status", "merchant_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    spu_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, comment="商品编号，唯一")
    merchant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="商家账号 id（逻辑引用 gateway.users.id）")
    category_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("category.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ON_SALE", comment="ON_SALE/OFF_SALE")


class Sku(TimestampMixin, Base):
    """SKU（库存量单位）：销售属性区分，独立维护价格与库存。"""

    __tablename__ = "sku"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, comment="SKU 编号，唯一")
    spu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("spu.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sale_attrs: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="销售属性，如 {color: 红, size: L}")
    price: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="售价（分→元，DECIMAL）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ON_SALE", comment="ON_SALE/OFF_SALE")

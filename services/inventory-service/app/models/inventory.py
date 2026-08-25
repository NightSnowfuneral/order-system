"""库存域模型（inventory_db）：库存 / 流水 / 预占记录。

并发安全设计（docs/inventory-flow.md）：
- inventory.sku_id 唯一：并发扣减走单行原子 UPDATE（WHERE sku_id AND available>=qty）
- inventory_log.biz_key 唯一：库存操作幂等键
- inventory_reservation (order_no, sku_id) 唯一 + status 状态机：
  防重复释放/确认 —— release/confirm 必须条件 UPDATE status='RESERVED' 成功才执行
"""
from sqlalchemy import BigInteger, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class Inventory(TimestampMixin, Base):
    """库存（SKU 维度，三字段模型：可售/锁定/已售）。"""

    __tablename__ = "inventory"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True, comment="SKU id（逻辑引用 product.sku.id）")
    sku_no: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="SKU 编号（冗余展示/审计）")
    merchant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="商家 id（数据隔离）")
    available: Mapped[int] = mapped_column(default=0, comment="可售库存")
    locked: Mapped[int] = mapped_column(default=0, comment="锁定库存（已下单未发货）")
    sold: Mapped[int] = mapped_column(default=0, comment="已售库存（累计）")
    version: Mapped[int] = mapped_column(default=0, comment="乐观锁版本（对账/审计用）")


class InventoryLog(TimestampMixin, Base):
    """库存流水：每次变动必须记录，幂等键唯一，支持审计追溯。"""

    __tablename__ = "inventory_log"
    __table_args__ = (
        Index("idx_log_sku_created", "sku_id", "created_at"),
        Index("idx_log_biz_no", "biz_no"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    biz_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, comment="幂等键，如 order_no+sku_id+op")
    op_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="occupy/release/confirm/refund/adjust")
    quantity: Mapped[int] = mapped_column(default=0, comment="变动数量（adjust 可为负）")
    before_available: Mapped[int] = mapped_column(default=0)
    after_available: Mapped[int] = mapped_column(default=0)
    before_locked: Mapped[int] = mapped_column(default=0)
    after_locked: Mapped[int] = mapped_column(default=0)
    before_sold: Mapped[int] = mapped_column(default=0)
    after_sold: Mapped[int] = mapped_column(default=0)
    biz_no: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="业务单号 order_no/after_sale_no")
    operator: Mapped[str] = mapped_column(String(64), nullable=False, default="SYSTEM")
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)


class InventoryReservation(TimestampMixin, Base):
    """库存预占记录：防止重复释放/重复确认（幂等 + 状态机）。"""

    __tablename__ = "inventory_reservation"
    __table_args__ = (
        UniqueConstraint("order_no", "sku_id", name="uk_reservation_order_sku"),
        Index("idx_reservation_sku", "sku_id"),
        Index("idx_reservation_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="订单号")
    sku_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    merchant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="商家 id（审计）")
    quantity: Mapped[int] = mapped_column(default=0, comment="预占数量")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="RESERVED", comment="RESERVED/RELEASED/CONFIRMED")

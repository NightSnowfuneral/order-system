"""物流域模型（logistics_db）：物流单。

- order_no 唯一：一单一张物流单（发货幂等）
- tracking_no 索引：物流查询
"""
from sqlalchemy import BigInteger, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class LogisticsShipment(TimestampMixin, Base):
    __tablename__ = "logistics_shipments"
    __table_args__ = (Index("idx_shipment_tracking", "tracking_no"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    shipment_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="物流单号（业务），唯一")
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="订单号，唯一（一单一物流）")
    company: Mapped[str] = mapped_column(String(64), nullable=False, comment="物流公司")
    tracking_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="运单号")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="CREATED", comment="CREATED/SHIPPED/DELIVERED")
    shipped_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="发货时间（UTC）")

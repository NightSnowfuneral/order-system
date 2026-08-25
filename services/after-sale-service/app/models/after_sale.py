"""售后域模型（after_sale_db）：售后单 / 售后日志 / Outbox。

幂等设计：
- after_sale_no 唯一：售后单号
- 一单多售后场景允许多次申请（审核驳回后可重新申请），故 order_no 不唯一，建组合索引
- UNIQUE(order_no, type, status)：同单同类型最多一条进行中的售后，防止重复申请/重复退款
"""
from sqlalchemy import BigInteger, DECIMAL, DateTime, ForeignKey, Index, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class AfterSale(TimestampMixin, Base):
    """售后单。"""

    __tablename__ = "after_sales"
    __table_args__ = (
        UniqueConstraint("order_no", "type", "status", name="uk_aftersale_active"),
        Index("idx_aftersale_user_created", "user_id", "created_at"),
        Index("idx_aftersale_merchant_created", "merchant_id", "created_at"),
        Index("idx_aftersale_order", "order_no"),
        Index("idx_aftersale_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    after_sale_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="售后单号（业务），唯一")
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="订单号（逻辑引用 order.orders.order_no）")
    order_item_no: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="明细号（整单售后时为空，明细见 after_sale_items）")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="买家 id（逻辑引用 gateway.users.id）")
    merchant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="商家 id（逻辑引用 gateway.users.id）")
    type: Mapped[str] = mapped_column(String(16), nullable=False, comment="REFUND_ONLY（仅退款）/RETURN_REFUND（退货退款）")
    reason: Mapped[str] = mapped_column(String(255), nullable=False, comment="申请原因")
    refund_amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="退款金额（仅退款=订单总额；退货退款=明细合计）")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING_REVIEW", comment="状态机：PENDING_REVIEW/REVIEW_PASSED/REVIEW_REJECTED/RETURN_SHIPPED/REFUNDING/COMPLETED")
    refund_payment_no: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="退款支付单号（逻辑引用 payment.payments.payment_no）")
    rejected_reason: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="驳回原因")
    completed_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="完成时间（UTC）")
    return_company: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="退货物流公司（退货退款填写）")
    return_tracking_no: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="退货物流单号（退货退款填写）")
    return_shipped_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="退货发出时间（UTC）")


class AfterSaleItem(TimestampMixin, Base):
    """售后明细：退货退款按 order_item 维度；仅退款为整单快照（库存回补按明细逐 SKU 幂等）。"""

    __tablename__ = "after_sale_items"
    __table_args__ = (
        UniqueConstraint("after_sale_id", "order_item_no", name="uk_aftersale_items"),
        Index("idx_aftersale_items_sale", "after_sale_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    after_sale_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("after_sales.id"), nullable=False)
    order_item_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="订单明细号（逻辑引用 order.order_items.item_no）")
    sku_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="SKU id（逻辑引用 product.sku.id）")
    quantity: Mapped[int] = mapped_column(default=0, comment="退货数量")
    unit_price: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="单价快照（下单时价格）")
    refund_amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="明细退款金额=单价*数量")


class AfterSaleLog(TimestampMixin, Base):
    """售后状态流转记录：每次状态变更必须写入。"""

    __tablename__ = "after_sale_logs"
    __table_args__ = (
        Index("idx_aftersale_log_sale_created", "after_sale_id", "created_at"),
        Index("idx_aftersale_log_to", "to_status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    after_sale_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("after_sales.id"), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str] = mapped_column(String(24), nullable=False)
    operator: Mapped[str] = mapped_column(String(64), nullable=False)
    operator_type: Mapped[str] = mapped_column(String(16), nullable=False, default="USER")
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)


class OutboxEvent(TimestampMixin, Base):
    """Outbox 本地消息表（与订单库结构一致，docs/consistency.md）。"""

    __tablename__ = "outbox_events"
    __table_args__ = (Index("idx_outbox_status_next_retry", "status", "next_retry_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    aggregate_type: Mapped[str] = mapped_column(String(32), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="链路追踪 ID（继承请求 request_id）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    retry_count: Mapped[int] = mapped_column(default=0)
    next_retry_at: Mapped[object | None] = mapped_column(DateTime, nullable=True)

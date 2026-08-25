"""支付域模型（payment_db）：支付单 / 回调记录 / 退款单 / Outbox。

幂等设计：
- payment_no 唯一：支付单号（回调幂等键）
- payment_callbacks.callback_id 唯一：回调去重（重复回调只处理一次）
- 订单号可多次发起支付（失败重试），故 order_no 不唯一，建组合索引
- payment_refunds.after_sale_no 唯一：退款幂等键（F09 同一售后单只退一次款）
"""
from sqlalchemy import BigInteger, DECIMAL, DateTime, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class Payment(TimestampMixin, Base):
    """支付单（模拟支付）。"""

    __tablename__ = "payments"
    __table_args__ = (
        Index("idx_payments_order_created", "order_no", "created_at"),
        Index("idx_payments_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    payment_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="支付单号，唯一（回调幂等键）")
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="订单号（逻辑引用 order.orders.order_no）")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="买家 id（逻辑引用 gateway.users.id）")
    method: Mapped[str] = mapped_column(String(16), nullable=False, comment="wechat/alipay/bankcard")
    amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="支付金额")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING", comment="PENDING/SUCCESS/FAILED/REFUNDED")
    refunded_amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, default=0, comment="累计退款金额")
    paid_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="支付时间（UTC）")
    refunded_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="退款时间（UTC）")


class PaymentRefund(TimestampMixin, Base):
    """退款单（F09 售后执行退款）：after_sale_no 唯一 = 退款幂等键。

    本系统同步执行退款（模拟支付），退款单仅留 SUCCESS 记录供审计；
    同一售后单重复请求退款 → 幂等返回首笔结果（不重复扣钱、不重复发事件）。
    """

    __tablename__ = "payment_refunds"
    __table_args__ = (
        Index("idx_payment_refunds_payment", "payment_no"),
        Index("idx_payment_refunds_order", "order_no"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    payment_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="支付单号（逻辑引用 payments.payment_no）")
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, comment="订单号")
    after_sale_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="售后单号（退款幂等键，唯一）")
    amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="退款金额")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="SUCCESS", comment="退款状态（SUCCESS）")
    refunded_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="退款时间（UTC）")


class PaymentCallback(TimestampMixin, Base):
    """支付回调记录：验签、幂等去重。"""

    __tablename__ = "payment_callbacks"
    __table_args__ = (Index("idx_callback_payment", "payment_no"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    payment_no: Mapped[str] = mapped_column(String(64), nullable=False)
    callback_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="回调流水 ID（去重键）")
    signature: Mapped[str] = mapped_column(String(255), nullable=False, comment="回调签名")
    raw_body: Mapped[str] = mapped_column(Text, nullable=False, comment="原始回调体")
    process_status: Mapped[str] = mapped_column(String(16), nullable=False, default="SUCCESS", comment="SUCCESS/FAILED")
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

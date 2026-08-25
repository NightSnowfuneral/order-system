"""订单域模型（order_db）：订单 / 明细 / 状态日志 / Outbox。

索引设计（百万级订单查询，见 docs/database.md）：
- (user_id, created_at)：买家视角列表（用户+时间）
- (merchant_id, created_at)：商家视角列表
- (status, created_at)：状态+时间筛选
- (status, expire_at)：超时取消任务扫描
- order_no / client_request_id 唯一：订单查询与创建幂等
"""
from sqlalchemy import BigInteger, Boolean, DECIMAL, DateTime, ForeignKey, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class Order(TimestampMixin, Base):
    """订单主表。"""

    __tablename__ = "orders"
    __table_args__ = (
        Index("idx_orders_user_created", "user_id", "created_at"),
        Index("idx_orders_merchant_created", "merchant_id", "created_at"),
        Index("idx_orders_status_created", "status", "created_at"),
        Index("idx_orders_status_expire", "status", "expire_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="订单号，唯一")
    client_request_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, comment="客户端幂等键（创建订单防重）"
    )
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="买家 id（逻辑引用 gateway.users.id）")
    merchant_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="商家 id（逻辑引用 gateway.users.id）")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING_PAYMENT", comment="订单状态机，见 docs/order-flow.md")
    total_amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="订单总额=明细之和+运费")
    freight_amount: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, default=0, comment="运费")
    receiver_name: Mapped[str] = mapped_column(String(64), nullable=False)
    receiver_phone: Mapped[str] = mapped_column(String(32), nullable=False, comment="收货电话（API 层脱敏展示）")
    receiver_address: Mapped[str] = mapped_column(String(255), nullable=False)
    expire_at: Mapped[object] = mapped_column(DateTime, nullable=False, comment="超时时间（创建+30分钟，UTC）")
    paid_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="支付时间（UTC）")
    shipped_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="发货时间（UTC）")
    cancelled_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="取消时间（UTC）")
    completed_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="完成时间（UTC）")
    stock_released: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
        comment="取消后库存是否已释放（超时取消补偿标记，F08）")


class OrderItem(TimestampMixin, Base):
    """订单明细：每个明细对应一个 SKU。"""

    __tablename__ = "order_items"
    __table_args__ = (Index("idx_items_sku", "sku_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    item_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="明细号，唯一")
    order_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("orders.id"), nullable=False)
    sku_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="SKU id（逻辑引用 product.sku.id）")
    sku_name: Mapped[str] = mapped_column(String(128), nullable=False)
    sku_price: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="下单时价格快照")
    quantity: Mapped[int] = mapped_column(default=1)
    subtotal: Mapped[float] = mapped_column(DECIMAL(10, 2), nullable=False, comment="小计=价格*数量")


class OrderStatusLog(TimestampMixin, Base):
    """订单状态流转记录：每次状态变更必须写入。"""

    __tablename__ = "order_status_logs"
    __table_args__ = (
        Index("idx_status_log_order_created", "order_id", "created_at"),
        Index("idx_status_log_to", "to_status", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("orders.id"), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="原状态，创建时为 NULL")
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    operator: Mapped[str] = mapped_column(String(64), nullable=False, comment="操作人（用户 id / SYSTEM）")
    operator_type: Mapped[str] = mapped_column(String(16), nullable=False, default="USER", comment="USER/MERCHANT/SYSTEM")
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True)


class OutboxEvent(TimestampMixin, Base):
    """Outbox 本地消息表：业务表同一事务写入，relay 发布到 RabbitMQ（docs/consistency.md）。"""

    __tablename__ = "outbox_events"
    __table_args__ = (Index("idx_outbox_status_next_retry", "status", "next_retry_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="事件 ID（UUID），消费幂等键")
    aggregate_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="聚合类型，如 order")
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="聚合标识，如订单号")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="事件类型，如 order.inventory_confirmed")
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, comment="事件体 JSON")
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", comment="链路追踪 ID（继承请求 request_id）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING", comment="PENDING/SENT/FAILED")
    retry_count: Mapped[int] = mapped_column(default=0)
    next_retry_at: Mapped[object | None] = mapped_column(DateTime, nullable=True, comment="下次重试时间（UTC）")

"""order-service 服务 ORM 模型聚合导出。"""
from app.models.base import Base
from app.models.order import Order, OrderItem, OrderStatusLog, OutboxEvent

__all__ = ["Base", "Order", "OrderItem", "OrderStatusLog", "OutboxEvent"]

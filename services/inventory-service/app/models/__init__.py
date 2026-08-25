"""inventory-service 服务 ORM 模型聚合导出。"""
from app.models.base import Base
from app.models.inventory import Inventory, InventoryLog, InventoryReservation

__all__ = ["Base", "Inventory", "InventoryLog", "InventoryReservation"]

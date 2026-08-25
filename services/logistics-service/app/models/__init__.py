"""logistics-service 服务 ORM 模型聚合导出。"""
from app.models.base import Base
from app.models.shipment import LogisticsShipment

__all__ = ["Base", "LogisticsShipment"]

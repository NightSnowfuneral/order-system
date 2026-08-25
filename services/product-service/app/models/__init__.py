"""product-service 服务 ORM 模型聚合导出。"""
from app.models.base import Base
from app.models.product import Category, Sku, Spu

__all__ = ["Base", "Category", "Spu", "Sku"]

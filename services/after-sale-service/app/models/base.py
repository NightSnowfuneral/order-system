"""after-sale-service 服务 ORM 基类（独立 metadata，Alembic 独立迁移）。"""
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass

"""Repository 层：SPU / SKU / 分类 的数据访问（SQLAlchemy 2.x，禁止裸 SQL 拼接）。

每个 Repository 绑定一个 Session（由 get_db 依赖注入），只操作 product_db。
"""
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.product import Category, Sku, Spu


class SpuRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, spu: Spu) -> Spu:
        self.session.add(spu)
        return spu

    def get_by_id(self, spu_id: int) -> Spu | None:
        return self.session.get(Spu, spu_id)

    def get_by_merchant_and_id(self, spu_id: int, merchant_id: int) -> Spu | None:
        return self.session.scalar(
            select(Spu).where(Spu.id == spu_id, Spu.merchant_id == merchant_id)
        )

    def count_by_category(self, category_id: int) -> int:
        return self.session.scalar(
            select(func.count()).select_from(Spu).where(Spu.category_id == category_id)
        ) or 0

    def page(
        self,
        *,
        page: int,
        page_size: int,
        merchant_id: int | None = None,
        category_id: int | None = None,
        keyword: str | None = None,
        status: str | None = None,
    ) -> tuple[list[Spu], int]:
        """分页查询（商家视角带 merchant_id；买家视角由调用方保证 status 约束）。"""
        stmt = select(Spu)
        if merchant_id is not None:
            stmt = stmt.where(Spu.merchant_id == merchant_id)
        if category_id is not None:
            stmt = stmt.where(Spu.category_id == category_id)
        if keyword:
            stmt = stmt.where(Spu.name.like(f"%{keyword}%"))
        if status:
            stmt = stmt.where(Spu.status == status)

        total = self.session.scalar(
            select(func.count()).select_from(stmt.subquery())
        ) or 0
        rows = self.session.scalars(
            stmt.order_by(Spu.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return list(rows), total


class SkuRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, sku: Sku) -> Sku:
        self.session.add(sku)
        return sku

    def list_by_spu(self, spu_id: int, status: str | None = None) -> list[Sku]:
        stmt = select(Sku).where(Sku.spu_id == spu_id)
        if status:
            stmt = stmt.where(Sku.status == status)
        return list(self.session.scalars(stmt.order_by(Sku.id)).all())

    def get_with_spu(self, sku_id: int) -> tuple[Sku, Spu] | None:
        """SKU + 所属 SPU（内部下单校验用：一次 join 取商家归属与名称/价格快照）。"""
        row = self.session.execute(
            select(Sku, Spu).join(Spu, Sku.spu_id == Spu.id).where(Sku.id == sku_id)
        ).first()
        return (row[0], row[1]) if row is not None else None


class CategoryRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(self, category_id: int) -> Category | None:
        return self.session.get(Category, category_id)

    def list_active(self) -> list[Category]:
        """分类查询：仅返回启用（ACTIVE）分类。"""
        return list(
            self.session.scalars(
                select(Category)
                .where(Category.status == "ACTIVE")
                .order_by(Category.sort, Category.id)
            ).all()
        )

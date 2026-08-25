"""Repository 层：售后单 / 售后明细 / 状态日志 数据访问（只操作 after_sale_db）。

幂等设计（需求 5.5 / C-7）：
- after_sales.after_sale_no 唯一：售后单号
- UNIQUE(order_no, type, status)：同单同类型同状态最多一条（防重复申请/重复退款，
  终态后状态变化允许重新申请）
- 重复审核/重复收货/退款重试由状态机幂等 + 应用层守卫处理
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.constants import ACTIVE_STATUSES
from app.models.after_sale import AfterSale, AfterSaleItem, AfterSaleLog


class AfterSaleRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, after_sale: AfterSale) -> AfterSale:
        self.session.add(after_sale)
        return after_sale

    def get_by_after_sale_no(self, after_sale_no: str) -> AfterSale | None:
        return self.session.scalar(
            select(AfterSale).where(AfterSale.after_sale_no == after_sale_no)
        )

    def get_active_by_order_and_type(self, order_no: str, sale_type: str) -> AfterSale | None:
        """应用层「每订单最多一条进行中售后」检查（与 uk_aftersale_active 兜底）。"""
        return self.session.scalar(
            select(AfterSale).where(
                AfterSale.order_no == order_no,
                AfterSale.type == sale_type,
                AfterSale.status.in_(tuple(ACTIVE_STATUSES)),
            ).limit(1)
        )

    def list_for_refund_retry(self, statuses: tuple[str, ...], before_time, limit: int) -> list[AfterSale]:
        """退款重试扫描：停留在退款执行/待推进状态且超时的售后单。

        before_time 为 None 时不做时间过滤（手动触发立即重试全部卡住单）。
        """
        stmt = select(AfterSale).where(AfterSale.status.in_(statuses))
        if before_time is not None:
            stmt = stmt.where(AfterSale.updated_at < before_time)
        return list(
            self.session.scalars(
                stmt.order_by(AfterSale.updated_at).limit(limit)
            ).all()
        )

    def page(
        self,
        *,
        page: int,
        page_size: int,
        user_id: int | None = None,
        merchant_id: int | None = None,
        status: str | None = None,
        order_no: str | None = None,
    ) -> tuple[list[AfterSale], int]:
        """售后分页（数据隔离：BUYER 传 user_id，MERCHANT 传 merchant_id，必传其一）。"""
        from sqlalchemy import func

        stmt = select(AfterSale)
        if user_id is not None:
            stmt = stmt.where(AfterSale.user_id == user_id)
        if merchant_id is not None:
            stmt = stmt.where(AfterSale.merchant_id == merchant_id)
        if status:
            stmt = stmt.where(AfterSale.status == status)
        if order_no:
            stmt = stmt.where(AfterSale.order_no == order_no)
        total = self.session.scalar(
            select(func.count()).select_from(stmt.subquery())
        ) or 0
        rows = self.session.scalars(
            stmt.order_by(AfterSale.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).all()
        return list(rows), total


class AfterSaleItemRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_by_after_sale(self, after_sale_id: int) -> list[AfterSaleItem]:
        return list(
            self.session.scalars(
                select(AfterSaleItem)
                .where(AfterSaleItem.after_sale_id == after_sale_id)
                .order_by(AfterSaleItem.id)
            ).all()
        )

    def add_all(self, items: list[AfterSaleItem]) -> None:
        self.session.add_all(items)


class AfterSaleLogRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, log: AfterSaleLog) -> AfterSaleLog:
        self.session.add(log)
        return log

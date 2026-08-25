"""Repository 层：订单 / 明细 / 状态日志 数据访问（SQLAlchemy 2.x，只操作 order_db）。

索引设计（百万级订单查询）：
- (user_id, created_at) / (merchant_id, created_at)：买家/商家视角列表
- order_no / client_request_id 唯一：订单查询与创建幂等
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.order import Order, OrderItem, OrderStatusLog


class OrderRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, order: Order) -> Order:
        self.session.add(order)
        return order

    def get_by_order_no(self, order_no: str) -> Order | None:
        return self.session.scalar(select(Order).where(Order.order_no == order_no))

    def get_by_client_request_id(self, client_request_id: str) -> Order | None:
        """幂等键查询：同一 client_request_id 重复下单返回原订单。"""
        return self.session.scalar(
            select(Order).where(Order.client_request_id == client_request_id)
        )

    def page(
        self,
        *,
        page: int,
        page_size: int,
        user_id: int | None = None,
        merchant_id: int | None = None,
        status: str | None = None,
    ) -> tuple[list[Order], int]:
        """分页查询（数据隔离由调用方强制附加 user_id / merchant_id 条件）。"""
        stmt = select(Order)
        if user_id is not None:
            stmt = stmt.where(Order.user_id == user_id)
        if merchant_id is not None:
            stmt = stmt.where(Order.merchant_id == merchant_id)
        if status:
            stmt = stmt.where(Order.status == status)

        total = self.session.scalar(
            select(func.count()).select_from(stmt.subquery())
        ) or 0
        rows = self.session.scalars(
            stmt.order_by(Order.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return list(rows), total


class OrderItemRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_by_order(self, order_id: int) -> list[OrderItem]:
        return list(
            self.session.scalars(
                select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.id)
            ).all()
        )

    def counts_by_orders(self, order_ids: list[int]) -> dict[int, int]:
        """批量统计明细数（避免列表页 N+1）。"""
        if not order_ids:
            return {}
        rows = self.session.execute(
            select(OrderItem.order_id, func.count())
            .where(OrderItem.order_id.in_(order_ids))
            .group_by(OrderItem.order_id)
        ).all()
        return {order_id: count for order_id, count in rows}


class OrderStatusLogRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_by_order(self, order_id: int) -> list[OrderStatusLog]:
        return list(
            self.session.scalars(
                select(OrderStatusLog)
                .where(OrderStatusLog.order_id == order_id)
                .order_by(OrderStatusLog.id)
            ).all()
        )

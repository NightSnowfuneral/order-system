"""物流仓储（logistics_db）：物流单读写。"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.shipment import LogisticsShipment


class ShipmentRepository:
    """物流单仓储：order_no 唯一（一单一物流，发货幂等）。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, shipment: LogisticsShipment) -> LogisticsShipment:
        self.session.add(shipment)
        return shipment

    def get_by_order_no(self, order_no: str) -> LogisticsShipment | None:
        return self.session.scalar(
            select(LogisticsShipment).where(LogisticsShipment.order_no == order_no)
        )

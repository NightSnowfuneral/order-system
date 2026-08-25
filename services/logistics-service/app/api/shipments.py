"""物流接口（需求 5.5）：物流查询 / 物流状态同步。

权限：
- GET  /api/v1/logistics/shipments/{order_no} → logistics:view_self（BUYER，只能查自己的）
- POST /api/v1/logistics/shipments/{order_no}/sync → logistics:sync（SYSTEM 专属，roles 收窄）
  —— 模拟第三方物流系统回传状态（IN_TRANSIT / DELIVERED），普通角色无法调用。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client
from app.application.logistics_service import LogisticsService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from app.schemas.shipment import ShipmentSyncRequest
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/logistics/shipments", tags=["shipments"])
settings = get_settings()


def _service(session: Session, client: ServiceClient) -> LogisticsService:
    return LogisticsService(session, client)


@router.get("/{order_no}")
def get_shipment(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.LOGISTICS_VIEW_SELF)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """查询物流（BUYER）：只能查自己的订单（他人订单 403）。"""
    out = _service(session, client).get(user, order_no)
    return success(out.model_dump(mode="json"))


@router.post("/{order_no}/sync")
def sync_shipment(
    order_no: str,
    data: ShipmentSyncRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.LOGISTICS_SYNC,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """物流状态同步（SYSTEM 专属）：SHIPPED → IN_TRANSIT → DELIVERED（幂等）。"""
    out = _service(session, client).sync(user, order_no, data)
    return success(out.model_dump(mode="json"))

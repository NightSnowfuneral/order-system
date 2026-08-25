"""物流内部端点（SYSTEM 专属，服务间 REST 调用）。

- POST /api/v1/internal/shipments   → 创建物流单（order-service 发货调用，logistics:create）
- GET  /api/v1/internal/shipments/{order_no} → 物流单只读（order-service 详情聚合，logistics:view）

权限与角色双重收窄（roles=[SYSTEM]）：普通 BUYER/MERCHANT 无法调用。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client
from app.application.logistics_service import LogisticsService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from app.schemas.shipment import ShipmentCreateOut, ShipmentCreateRequest, ShipmentOut
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/internal/shipments", tags=["internal-logistics"])
settings = get_settings()


def _service(session: Session, client: ServiceClient) -> LogisticsService:
    return LogisticsService(session, client)


@router.post("")
def create_shipment(
    data: ShipmentCreateRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.LOGISTICS_CREATE,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """创建物流单（发货）：order_no 唯一幂等（重复发货返回已有物流单）。"""
    out = _service(session, client).create_shipment(user, data)
    return success(out.model_dump(mode="json"))


@router.get("/{order_no}")
def get_shipment_internal(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.LOGISTICS_VIEW,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """物流单只读查询（内部）：未发货返回 data=null（订单详情聚合降级）。"""
    shipment = _service(session, client).get_for_order(order_no)
    data = ShipmentOut.model_validate(shipment).model_dump(mode="json") if shipment else None
    return success(data=data)

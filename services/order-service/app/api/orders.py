"""订单 API（对外）：创建 / 列表 / 详情 / 取消 / 发货 / 确认收货。

权限（seed 装配，order:view_self / cancel_self / confirm_self 为 BUYER 专属）：
- POST   /orders                → order:create        （BUYER）
- GET    /orders、/{order_no}   → order:view_self 或 order:view_merchant
- POST   /orders/{no}/cancel    → order:cancel_self   （BUYER）
- POST   /orders/{no}/ship      → order:ship          （MERCHANT）
- POST   /orders/{no}/confirm   → order:confirm_self  （BUYER）
数据隔离（买家/商家横向越权）由 Application Service 层强制（BuyerDataScope /
MerchantDataScope）。状态变更一律走 OrderStateMachine，本层禁止修改 order.status。
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client, require_any_permission
from app.application.order_service import OrderService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from app.schemas.order import OrderCreateRequest, ShipRequest
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM

router = APIRouter(prefix="/api/v1/orders", tags=["orders"])
settings = get_settings()


def _service(session: Session, client: ServiceClient) -> OrderService:
    return OrderService(session, client)


@router.post("")
def create_order(
    body: OrderCreateRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CREATE)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """创建订单（BUYER）：校验商品 → 库存预占 → 创建订单/明细/状态日志/Outbox（F01）。"""
    out = _service(session, client).create(user, body)
    return success(out.model_dump(mode="json"))


@router.get("")
def list_orders(
    status: str | None = Query(default=None, description="状态过滤（可选）"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(require_any_permission(settings.jwt_secret,
                                                PERM.ORDER_VIEW_SELF, PERM.ORDER_VIEW_MERCHANT)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """订单列表（F10）：买家只见自己的订单；商家只见本商户订单。"""
    out = _service(session, client).query(user, status=status, page=page, page_size=page_size)
    return success(out.model_dump(mode="json"))


@router.get("/{order_no}")
def get_order(
    order_no: str,
    user: dict = Depends(require_any_permission(settings.jwt_secret,
                                                PERM.ORDER_VIEW_SELF, PERM.ORDER_VIEW_MERCHANT)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """订单详情（含明细 + 状态流转日志）；他人订单/他商户订单 → 403。"""
    out = _service(session, client).detail(user, order_no)
    return success(out.model_dump(mode="json"))


@router.post("/{order_no}/cancel")
def cancel_order(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CANCEL_SELF)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """取消自己的待支付订单（重复取消幂等）；取消成功释放库存（F04）。"""
    out = _service(session, client).cancel(user, order_no)
    return success(out.model_dump(mode="json"))


@router.post("/{order_no}/ship")
def ship_order(
    order_no: str,
    body: ShipRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_SHIP)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """商家发货（仅本商户订单，需求 5.5）：填写物流公司与物流单号；
    PENDING_SHIPMENT → SHIPPED（记 shipped_at）+ 创建物流单 + OrderShipped Outbox。"""
    out = _service(session, client).ship(user, order_no, body)
    return success(out.model_dump(mode="json"))


@router.post("/{order_no}/confirm")
def confirm_order(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CONFIRM_SELF)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """买家确认自己的待签收订单（重复确认幂等）：SHIPPED → COMPLETED。"""
    out = _service(session, client).confirm(user, order_no)
    return success(out.model_dump(mode="json"))

"""售后接口（需求 5.5 F09）：申请 / 审核 / 退货物流 / 确认收货 / 查询。

权限与数据隔离（用户规定）：
- POST   /api/v1/after-sales                       → after_sale:create（BUYER，只能给自己的订单申请）
- GET    /api/v1/after-sales                       → view_self / audit / receive（任一）
- GET    /api/v1/after-sales/{no}                  → 同上（BUYER 只见自己的，MERCHANT 只见本商户的）
- POST   /api/v1/after-sales/{no}/review           → after_sale:audit（MERCHANT，本商户）
- POST   /api/v1/after-sales/{no}/return-ship      → after_sale:return_ship（BUYER，自己的）
- POST   /api/v1/after-sales/{no}/receive          → after_sale:receive（MERCHANT，本商户）
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client, require_any_permission
from app.application.after_sale_service import AfterSaleService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from app.schemas.after_sale import (
    AfterSaleCreateRequest,
    ReturnShipRequest,
    ReviewRequest,
)
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM

router = APIRouter(prefix="/api/v1/after-sales", tags=["after-sales"])
settings = get_settings()

# 查询共享端点：买家 view_self / 商家 audit|receive（数据隔离在服务层）
VIEW_PERMISSIONS = (PERM.AFTER_SALE_VIEW_SELF, PERM.AFTER_SALE_AUDIT, PERM.AFTER_SALE_RECEIVE)


def _service(session: Session, client: ServiceClient) -> AfterSaleService:
    return AfterSaleService(session, client)


@router.post("")
def create_after_sale(
    data: AfterSaleCreateRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.AFTER_SALE_CREATE)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """申请售后（BUYER）：仅退款（整单全额）/ 退货退款（按明细，部分退货按明细允许）。"""
    out = _service(session, client).create(user, data)
    return success(out.model_dump(mode="json"))


@router.get("")
def query_after_sales(
    status: str | None = Query(default=None, max_length=24),
    order_no: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(require_any_permission(settings.jwt_secret, *VIEW_PERMISSIONS)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """售后列表（BUYER 自己的 / MERCHANT 本商户的，数据隔离在服务层）。"""
    out = _service(session, client).query(
        user, status=status, order_no=order_no, page=page, page_size=page_size,
    )
    return success(out.model_dump(mode="json"))


@router.get("/{after_sale_no}")
def get_after_sale(
    after_sale_no: str,
    user: dict = Depends(require_any_permission(settings.jwt_secret, *VIEW_PERMISSIONS)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """售后详情（含明细与状态日志；数据隔离在服务层）。"""
    out = _service(session, client).detail(user, after_sale_no)
    return success(out.model_dump(mode="json"))


@router.post("/{after_sale_no}/review")
def review_after_sale(
    after_sale_no: str,
    data: ReviewRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.AFTER_SALE_AUDIT)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """商家审核（MERCHANT）：同意（仅退款立即进入退款）/ 驳回（终态，可重新申请）。"""
    out = _service(session, client).review(user, after_sale_no, data)
    return success(out.model_dump(mode="json"))


@router.post("/{after_sale_no}/return-ship")
def return_ship(
    after_sale_no: str,
    data: ReturnShipRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.AFTER_SALE_RETURN_SHIP)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """填写退货物流（BUYER，退货退款审核通过后）。"""
    out = _service(session, client).return_ship(user, after_sale_no, data)
    return success(out.model_dump(mode="json"))


@router.post("/{after_sale_no}/receive")
def receive_return(
    after_sale_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.AFTER_SALE_RECEIVE)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """确认收到退货（MERCHANT，退货退款）：确认后自动执行退款。"""
    out = _service(session, client).receive(user, after_sale_no)
    return success(out.model_dump(mode="json"))

"""支付接口（需求 5.4）：发起支付 / 查询支付 / 支付回调。

权限：
- POST   /api/v1/payments           → payment:create（BUYER）
- GET    /api/v1/payments/{payment_no} → payment:view_self（BUYER，只能查自己的）
- POST   /api/v1/payments/callback  → payment:callback（SYSTEM 专属，roles 收窄）
  —— 普通 BUYER/MERCHANT 无此权限且角色不符，无法调用回调。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client
from app.application.payment_service import PaymentService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from app.schemas.payment import (
    PaymentCallbackOut,
    PaymentCallbackRequest,
    PaymentCreateRequest,
    PaymentOut,
)
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/payments", tags=["payments"])
settings = get_settings()


def _service(session: Session, client: ServiceClient) -> PaymentService:
    return PaymentService(session, client, settings.callback_sign_secret)


@router.post("")
def create_payment(
    data: PaymentCreateRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PAYMENT_CREATE)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """发起支付（BUYER）：验证订单后创建支付单（模拟，不接真实第三方）。"""
    out = _service(session, client).create(user, data)
    return success(out.model_dump(mode="json"))


@router.post("/callback")
def payment_callback(
    data: PaymentCallbackRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PAYMENT_CALLBACK,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """模拟第三方支付回调（SYSTEM 专属）：验签 → 幂等处理 → PaymentSucceeded 事件。"""
    out = _service(session, client).callback(user, data)
    return success(out.model_dump(mode="json"))


@router.get("/{payment_no}")
def get_payment(
    payment_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PAYMENT_VIEW_SELF)),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """查询自己的支付状态（BUYER；他人支付单 403）。"""
    out = _service(session, client).get(user, payment_no)
    return success(out.model_dump(mode="json"))

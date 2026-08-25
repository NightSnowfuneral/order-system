"""支付服务内部端点（F09 售后退款执行）：仅 SYSTEM 服务身份可调用。

权限：payment:refund + roles=[SYSTEM]（普通 BUYER/MERCHANT 无此权限且角色不符）。
调用方：after-sale-service（自签 SYSTEM token）——退款幂等（after_sale_no 唯一）。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client
from app.application.payment_service import PaymentService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from app.schemas.payment import PaymentRefundOut, PaymentRefundRequest
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/internal", tags=["internal"])
settings = get_settings()


def _service(session: Session, client: ServiceClient) -> PaymentService:
    return PaymentService(session, client, settings.callback_sign_secret)


@router.post("/payments/refund")
def refund_payment(
    data: PaymentRefundRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PAYMENT_REFUND,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """执行退款（SYSTEM 专属）：全额退款，after_sale_no 幂等（重复请求只退一次）。"""
    out = _service(session, client).refund(user, data)
    return success(out.model_dump(mode="json"))

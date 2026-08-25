"""售后服务内部端点（SYSTEM 专属）：手动触发退款重试。

权限：payment:refund + roles=[SYSTEM]（与支付退款同一系统权限收窄）。
退款执行各步骤幂等（payment_refunds.after_sale_no 唯一 / 库存回补 biz_key 唯一 /
订单状态机幂等），重复触发不产生重复业务影响。
"""
from fastapi import APIRouter, Depends

from app.api.deps import get_db, get_service_client
from app.application.after_sale_service import AfterSaleService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/internal", tags=["after-sales-internal"])
settings = get_settings()


@router.post("/after-sales/refund-retry")
def refund_retry(
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PAYMENT_REFUND,
                                            roles=[ROLE_SYSTEM])),
    session=Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 手动触发退款重试：扫描卡住的退款（REFUNDING / 仅退款已批准）立即重试，幂等。

    手动介入不等延迟（delay=0）；定时调度器走 refund_retry_delay_seconds 超时阈值。
    """
    processed = AfterSaleService(session, client).retry_refunds(user, delay_seconds=0)
    return success({"task": "refund_retry", "processed": processed})

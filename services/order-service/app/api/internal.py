"""内部订单接口（SYSTEM 专属，定时任务/服务间调用）：超时取消 / 自动确认收货 / 售后退款。

权限：order:cancel / order:confirm / order:refund 仅授予 SYSTEM 角色（seed 装配），
且本层 roles=[SYSTEM] 收窄 —— BUYER / MERCHANT 无这些权限，内部接口不暴露给外部用户。
批量任务端点（cancel-expired / auto-confirm）为手动触发入口，与后台调度器
（OrderJobScheduler）共享同一 OrderJobWorker，行为一致。
F09：POST /{order_no}/refunding 由 after-sale-service 审核通过/确认收货时同步调用。
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_service_client
from app.application.job_worker import OrderJobWorker
from app.application.order_service import OrderService
from app.config import get_settings
from app.infrastructure.service_client import ServiceClient
from shared.auth import require_permission
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/internal/orders", tags=["orders-internal"])
settings = get_settings()


class RefundingRequest(BaseModel):
    """售后进入退款请求（F09）：after_sale_no 仅用于状态日志备注。"""

    after_sale_no: str = Field(min_length=1, max_length=64, description="售后单号")
    type: str = Field(min_length=1, max_length=32, description="售后类型 REFUND_ONLY/RETURN_REFUND")


def _service(session: Session, client: ServiceClient) -> OrderService:
    return OrderService(session, client)


@router.get("/{order_no}")
def get_order_for_internal(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_VIEW,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 只读查询（payment-service 创建支付/回调时验证订单状态与金额）。"""
    out = _service(session, client).get_for_payment(order_no)
    return success(out)


@router.post("/{order_no}/timeout-cancel")
def timeout_cancel(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CANCEL,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 超时取消（定时任务扫描 (status, expire_at) 后调用）：PENDING_PAYMENT → CANCELLED + 回补。"""
    out = _service(session, client).timeout_cancel(user, order_no)
    return success(out.model_dump(mode="json"))


@router.post("/{order_no}/auto-confirm")
def auto_confirm(
    order_no: str,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CONFIRM,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 自动确认收货（定时任务调用）：SHIPPED → COMPLETED。"""
    out = _service(session, client).auto_confirm(user, order_no)
    return success(out.model_dump(mode="json"))


@router.post("/{order_no}/refunding")
def enter_refunding(
    order_no: str,
    data: RefundingRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_REFUND,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 售后进入退款（F09）：订单 → REFUNDING（幂等：已在退款中直接返回）。

    调用方：after-sale-service（审核通过/确认收货时，SYSTEM 身份）。
    """
    out = _service(session, client).enter_refunding(user, order_no, data.after_sale_no, data.type)
    return success(out.model_dump(mode="json"))


@router.post("/cancel-expired")
def cancel_expired_job(
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CANCEL,
                                            roles=[ROLE_SYSTEM])),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 手动触发任务 1：批量超时取消（PENDING_PAYMENT 到期 → CANCELLED + 释放库存）。

    幂等可重入：重复触发不重复迁移、不重复释放库存（第二遍补偿释放也幂等）。
    """
    processed = OrderJobWorker(client).run_cancel_expired()
    return success({"task": "cancel_expired", "processed": processed})


@router.post("/auto-confirm")
def auto_confirm_job(
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.ORDER_CONFIRM,
                                            roles=[ROLE_SYSTEM])),
    client: ServiceClient = Depends(get_service_client),
):
    """SYSTEM 手动触发任务 2：批量自动确认收货（SHIPPED 超 7 天 → COMPLETED，幂等）。"""
    processed = OrderJobWorker(client).run_auto_confirm()
    return success({"task": "auto_confirm", "processed": processed})

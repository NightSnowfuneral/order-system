"""内部库存接口（SYSTEM 专属，仅服务间调用）：预占 / 释放 / 确认。

权限：inventory:reserve / release / confirm 仅授予 SYSTEM 角色（seed 装配），
普通 BUYER/MERCHANT token 无这些权限 → 403，不暴露给外部用户。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.application.inventory_service import InventoryService
from app.schemas.inventory import ConfirmRequest, ReleaseRequest, ReserveRequest
from shared.auth import require_permission
from shared.config import get_settings
from shared.response import success
from shared.security import PERM

router = APIRouter(prefix="/api/v1/internal/inventory", tags=["inventory-internal"])
settings = get_settings("inventory-service")


def _service(session: Session) -> InventoryService:
    return InventoryService(session)


@router.post("/{sku_id}/occupy")
def occupy_inventory(
    sku_id: int,
    body: ReserveRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.INVENTORY_RESERVE)),
    session: Session = Depends(get_db),
):
    """库存预占（下单调用）：原子扣减 available→locked，幂等（order_no+sku_id+occupy）。"""
    out = _service(session).occupy(user, sku_id, body)
    return success(out.model_dump())


@router.post("/{sku_id}/release")
def release_inventory(
    sku_id: int,
    body: ReleaseRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.INVENTORY_RELEASE)),
    session: Session = Depends(get_db),
):
    """库存释放（取消/超时）：locked→available，幂等；已确认扣减的预占不可释放。"""
    out = _service(session).release(user, sku_id, body)
    return success(out.model_dump())


@router.post("/{sku_id}/confirm")
def confirm_inventory(
    sku_id: int,
    body: ConfirmRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.INVENTORY_CONFIRM)),
    session: Session = Depends(get_db),
):
    """库存确认扣减（发货）：locked→sold，幂等；已释放的预占不可确认。"""
    out = _service(session).confirm(user, sku_id, body)
    return success(out.model_dump())

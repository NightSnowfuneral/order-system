"""商家库存 API：查询 / 盘点调整 / 流水（数据隔离：只能操作自己的库存）。

权限（seed 装配）：
- GET /api/v1/inventory、/logs → inventory:view（MERCHANT / SYSTEM）
- POST /api/v1/inventory/{sku_id}/adjust → inventory:adjust（MERCHANT 高权限）
BUYER 无任何库存权限（seed 装配不含）→ 403。
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.application.inventory_service import InventoryService
from app.schemas.inventory import AdjustRequest
from shared.auth import require_permission
from shared.config import get_settings
from shared.response import success
from shared.security import PERM

router = APIRouter(prefix="/api/v1/inventory", tags=["inventory"])
settings = get_settings("inventory-service")


def _service(session: Session) -> InventoryService:
    return InventoryService(session)


@router.get("")
def list_inventory(
    sku_id: int | None = Query(default=None, ge=1, description="SKU 过滤"),
    keyword: str | None = Query(default=None, max_length=64, description="SKU 编号模糊"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.INVENTORY_VIEW)),
    session: Session = Depends(get_db),
):
    """库存查询（商家：merchant_id 隔离；SYSTEM：全量）。"""
    out = _service(session).query(
        user, sku_id=sku_id, keyword=keyword, page=page, page_size=page_size,
    )
    return success(out.model_dump(mode="json"))


@router.get("/logs")
def list_inventory_logs(
    sku_id: int | None = Query(default=None, ge=1, description="SKU 过滤"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.INVENTORY_VIEW)),
    session: Session = Depends(get_db),
):
    """库存流水（审计）：每次 reserve/release/confirm/adjust 都留痕。"""
    out = _service(session).logs(user, sku_id=sku_id, page=page, page_size=page_size)
    return success(out.model_dump(mode="json"))


@router.post("/{sku_id}/adjust")
def adjust_inventory(
    sku_id: int,
    body: AdjustRequest,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.INVENTORY_ADJUST)),
    session: Session = Depends(get_db),
):
    """库存盘点/手动调整（商家高权限）：delta 正负均可，调整后 available 不得为负。"""
    out = _service(session).adjust(user, sku_id, body)
    return success(out.model_dump(mode="json"))

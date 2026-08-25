"""内部商品接口（SYSTEM 专属，仅服务间调用）：SKU 快照查询。

权限：product:view 且角色必须为 SYSTEM（roles 收窄）。
order-service 下单时自签 SYSTEM token 调用本接口，获取 SKU 名称/价格快照
与商家归属（merchant_id）；BUYER / MERCHANT 即使持有 product:view 也因
角色不符 → 403，内部接口不暴露给外部用户。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.application.product_service import ProductService
from shared.auth import require_permission
from shared.config import get_settings
from shared.response import success
from shared.security import PERM, ROLE_SYSTEM

router = APIRouter(prefix="/api/v1/internal", tags=["products-internal"])
settings = get_settings("product-service")


def _service(session: Session) -> ProductService:
    return ProductService(session)


@router.get("/skus/{sku_id}")
def get_sku_for_order(
    sku_id: int,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_VIEW,
                                            roles=[ROLE_SYSTEM])),
    session: Session = Depends(get_db),
):
    """内部：SKU 快照查询（SYSTEM 专属）——存在性 / 状态 / 价格 / 商家归属。"""
    out = _service(session).get_sku_for_order(user, sku_id)
    return success(out.model_dump(mode="json"))

"""商品 API：SPU 创建 / 上下架 / 查询 / 详情（RESTful，统一响应与错误码）。

权限（seed 装配）：
- POST /products/spu            → product:create（MERCHANT）
- POST /products/spu/{id}/publish|unpublish → product:update（MERCHANT）
- GET  /products、/{id}、/categories → product:view（BUYER / MERCHANT）
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.application.product_service import ProductService
from app.schemas.product import SpuCreate
from shared.auth import require_permission
from shared.config import get_settings
from shared.response import success
from shared.security import PERM

router = APIRouter(prefix="/api/v1", tags=["products"])
settings = get_settings("product-service")


def _service(session: Session) -> ProductService:
    return ProductService(session)


@router.post("/products/spu")
def create_spu(
    body: SpuCreate,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_CREATE)),
    session: Session = Depends(get_db),
):
    """创建 SPU + 多个 SKU（merchant_id 强制取当前商家；新建默认下架）。"""
    out = _service(session).create_spu(user, body)
    return success(out.model_dump(mode="json"))


@router.post("/products/spu/{spu_id}/publish")
def publish_spu(
    spu_id: int,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_UPDATE)),
    session: Session = Depends(get_db),
):
    """上架商品（OFF_SALE → ON_SALE；重复上架 409；无 SKU 拒绝上架）。"""
    out = _service(session).publish(user, spu_id)
    return success(out.model_dump(mode="json"))


@router.post("/products/spu/{spu_id}/unpublish")
def unpublish_spu(
    spu_id: int,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_UPDATE)),
    session: Session = Depends(get_db),
):
    """下架商品（ON_SALE → OFF_SALE；重复下架 409）。"""
    out = _service(session).unpublish(user, spu_id)
    return success(out.model_dump(mode="json"))


@router.get("/products")
def list_products(
    keyword: str | None = Query(default=None, max_length=64, description="关键词（商品名模糊）"),
    category_id: int | None = Query(default=None, ge=1, description="分类过滤"),
    status: str | None = Query(default=None, description="状态过滤（商家视角可用；买家强制在售）"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_VIEW)),
    session: Session = Depends(get_db),
):
    """商品分页查询（数据隔离：商家只见自己的；买家只见允许购买的在售商品）。"""
    out = _service(session).query(
        user, keyword=keyword, category_id=category_id, status=status,
        page=page, page_size=page_size,
    )
    return success(out.model_dump(mode="json"))


@router.get("/products/{spu_id}")
def get_product(
    spu_id: int,
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_VIEW)),
    session: Session = Depends(get_db),
):
    """商品详情（买家：仅已上架且 SKU 在售；商家：仅自己的商品）。"""
    out = _service(session).detail(user, spu_id)
    return success(out.model_dump(mode="json"))


@router.get("/categories")
def list_categories(
    user: dict = Depends(require_permission(settings.jwt_secret, PERM.PRODUCT_VIEW)),
    session: Session = Depends(get_db),
):
    """分类查询：仅返回启用分类。"""
    items = [c.model_dump(mode="json") for c in _service(session).categories(user)]
    return success(items)

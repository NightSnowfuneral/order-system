"""商品域常量与领域规则（纯函数，不依赖基础设施）。

状态机：
- 新建 SPU 默认 OFF_SALE（下架），显式上架（publish）后才允许购买
- ON_SALE ↔ OFF_SALE 双向切换；重复操作（已上架再上架/已下架再下架）→ 409
- 上架前置条件：必须存在至少一个 SKU
"""
from decimal import Decimal

from shared import errors
from shared.exceptions import BadRequestError, ConflictError

# ---------------- 状态常量 ----------------
SPU_ON_SALE = "ON_SALE"
SPU_OFF_SALE = "OFF_SALE"
SPU_STATUSES = (SPU_ON_SALE, SPU_OFF_SALE)

CATEGORY_ACTIVE = "ACTIVE"
CATEGORY_INACTIVE = "INACTIVE"


# ---------------- 领域规则 ----------------
def assert_positive_price(price: Decimal) -> None:
    """SKU 售价必须大于 0。"""
    if price is None or Decimal(price) <= 0:
        raise BadRequestError("SKU 售价必须大于 0", code=errors.BAD_REQUEST)


def assert_skus_present(skus: list) -> None:
    """SPU 必须至少包含一个 SKU。"""
    if not skus:
        raise BadRequestError("SPU 必须至少包含一个 SKU", code=errors.BAD_REQUEST)


def assert_sale_attrs_unique(skus: list) -> None:
    """同一 SPU 内 SKU 的销售属性组合必须唯一（禁止重复规格）。"""
    import json

    seen: set[str] = set()
    for sku in skus:
        attrs = sku.sale_attrs or {}
        key = json.dumps(attrs, ensure_ascii=False, sort_keys=True)
        if key in seen:
            raise BadRequestError(
                f"SKU 销售属性重复: {attrs}", code=errors.BAD_REQUEST,
            )
        seen.add(key)


def assert_spu_can_publish(status: str) -> None:
    """上架状态校验：仅 OFF_SALE 可上架。"""
    if status == SPU_ON_SALE:
        raise ConflictError("商品已上架，请勿重复操作", code=errors.CONFLICT)


def assert_spu_can_unpublish(status: str) -> None:
    """下架状态校验：仅 ON_SALE 可下架。"""
    if status == SPU_OFF_SALE:
        raise ConflictError("商品已下架，请勿重复操作", code=errors.CONFLICT)

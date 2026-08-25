"""商品域规则单元测试（纯函数，不依赖数据库）。

覆盖：状态机（上下架）、销售属性唯一性、价格校验、SKU 必填。
"""
from decimal import Decimal

import pytest

from app.domain.constants import (
    SPU_OFF_SALE,
    SPU_ON_SALE,
    assert_positive_price,
    assert_sale_attrs_unique,
    assert_skus_present,
    assert_spu_can_publish,
    assert_spu_can_unpublish,
)
from shared import errors
from shared.exceptions import BadRequestError, ConflictError


def _sku(sale_attrs, price="10.00"):
    return type("Sku", (), {"sale_attrs": sale_attrs, "price": price})()


# ---------------- 状态机 ----------------
def test_publish_requires_off_sale():
    assert_spu_can_publish(SPU_OFF_SALE)  # 不抛
    with pytest.raises(ConflictError) as ei:
        assert_spu_can_publish(SPU_ON_SALE)  # 已上架重复上架
    assert ei.value.code == errors.CONFLICT


def test_unpublish_requires_on_sale():
    assert_spu_can_unpublish(SPU_ON_SALE)  # 不抛
    with pytest.raises(ConflictError) as ei:
        assert_spu_can_unpublish(SPU_OFF_SALE)  # 已下架重复下架
    assert ei.value.code == errors.CONFLICT


# ---------------- SKU 必填 ----------------
def test_spu_requires_at_least_one_sku():
    with pytest.raises(BadRequestError) as ei:
        assert_skus_present([])
    assert ei.value.code == errors.BAD_REQUEST
    assert_skus_present([_sku({})])  # 不抛


# ---------------- 价格 ----------------
def test_price_must_be_positive():
    assert_positive_price(Decimal("0.01"))  # 不抛
    for bad in (Decimal("0"), Decimal("-1")):
        with pytest.raises(BadRequestError) as ei:
            assert_positive_price(bad)
        assert ei.value.code == errors.BAD_REQUEST


# ---------------- 销售属性唯一 ----------------
def test_sale_attrs_must_be_unique():
    assert_sale_attrs_unique([_sku({"color": "红"}), _sku({"color": "蓝"})])  # 不抛
    with pytest.raises(BadRequestError) as ei:
        assert_sale_attrs_unique([
            _sku({"color": "红", "size": "L"}),
            _sku({"size": "L", "color": "红"}),  # 键序不同但组合相同 → 重复
        ])
    assert ei.value.code == errors.BAD_REQUEST


def test_sale_attrs_none_is_allowed_once():
    """未设置销售属性允许一个（不能出现两个无属性 SKU）。"""
    with pytest.raises(BadRequestError):
        assert_sale_attrs_unique([_sku(None), _sku(None)])

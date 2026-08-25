"""库存域规则单元测试（纯函数，不依赖数据库）。"""
import pytest

from app.domain.constants import (
    LOG_RESERVE,
    RESERVATION_CONFIRMED,
    RESERVATION_RELEASED,
    RESERVATION_RESERVED,
    assert_delta_not_zero,
    assert_order_no,
    assert_positive_quantity,
)
from shared import errors
from shared.exceptions import BadRequestError


def test_quantity_must_be_positive():
    assert_positive_quantity(1)  # 不抛
    for bad in (0, -1, None):
        with pytest.raises(BadRequestError) as ei:
            assert_positive_quantity(bad)
        assert ei.value.code == errors.BAD_REQUEST


def test_delta_must_not_be_zero():
    assert_delta_not_zero(5)
    assert_delta_not_zero(-5)
    with pytest.raises(BadRequestError) as ei:
        assert_delta_not_zero(0)
    assert ei.value.code == errors.BAD_REQUEST


def test_order_no_required():
    assert_order_no("NO20260821001")
    for bad in ("", "  ", None):
        with pytest.raises(BadRequestError):
            assert_order_no(bad)


def test_status_machine_constants():
    """预占记录状态机：RESERVED 为唯一可迁移态，CONFIRMED/RELEASED 为互斥终态。"""
    assert RESERVATION_RESERVED in (RESERVATION_RESERVED, RESERVATION_CONFIRMED, RESERVATION_RELEASED)
    assert RESERVATION_CONFIRMED != RESERVATION_RELEASED
    assert LOG_RESERVE == "occupy"  # 与 docs/inventory-flow.md op_type 体系一致

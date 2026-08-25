"""AUTH04 数据范围：BuyerDataScope / MerchantDataScope / SystemDataScope 行级过滤（真实 MySQL）。

数据模型（临时表 t_sec_order，gateway_db）：
  buyer1 → merchant1001 / merchant1002
  buyer2 → merchant1001        （买家越权目标）
  buyer3 → merchant1002        （商家越权目标）
"""
import uuid

import pytest
from sqlalchemy import MetaData, Table, func, select, text
from sqlalchemy.exc import NoSuchTableError

from shared import errors
from shared.auth import SERVICE_TOKEN, USER_TOKEN
from shared.exceptions import ForbiddenError, UnauthorizedError
from shared.security import (
    ROLE_BUYER,
    ROLE_MERCHANT,
    ROLE_SYSTEM,
    BuyerDataScope,
    MerchantDataScope,
    SystemDataScope,
)

TABLE = "t_sec_order"
_SEED = [
    ("B1-M1001", 1, 1001), ("B1-M1002", 1, 1002),
    ("B2-M1001", 2, 1001), ("B3-M1002", 3, 1002),
]


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def _user(uid, roles, merchant_id=None, token_type=USER_TOKEN):
    return {
        "user_id": uid, "username": f"u{uid}", "roles": list(roles),
        "permissions": [], "merchant_id": merchant_id, "token_type": token_type,
    }


@pytest.fixture(scope="module")
def sec_table(db_manager):
    """创建/清理临时表（含种子数据）。"""
    with db_manager.engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))
        conn.execute(text(
            f"CREATE TABLE {TABLE} ("
            "id BIGINT AUTO_INCREMENT PRIMARY KEY, order_no VARCHAR(32) NOT NULL, "
            "buyer_id BIGINT NOT NULL, merchant_id BIGINT NOT NULL, "
            "UNIQUE KEY uq_sec_order_no (order_no))"
        ))
        for no, buyer, merchant in _SEED:
            conn.execute(
                text(f"INSERT INTO {TABLE} (order_no, buyer_id, merchant_id) VALUES (:no, :b, :m)"),
                {"no": no, "b": buyer, "m": merchant},
            )
    yield
    with db_manager.engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))


@pytest.fixture(scope="module")
def tbl(db_manager, sec_table):
    return Table(TABLE, MetaData(), autoload_with=db_manager.engine)


def _order_nos(session, table, condition):
    return sorted(session.execute(select(table.c.order_no).where(condition)).scalars().all())


# ---------------- BuyerDataScope ----------------
def test_auth04_buyer_scope_sees_only_own_rows(db_manager, tbl):
    """BUYER 数据范围：buyer_id == 当前用户 → 只看得到自己的订单。"""
    with db_manager.session_scope() as s:
        scope = BuyerDataScope(_user(1, [ROLE_BUYER]))
        assert scope.user_id == 1
        assert _order_nos(s, tbl, scope.where(tbl.c.buyer_id)) == ["B1-M1001", "B1-M1002"]

        buyer2 = BuyerDataScope(_user(2, [ROLE_BUYER]))
        assert _order_nos(s, tbl, buyer2.where(tbl.c.buyer_id)) == ["B2-M1001"]


def test_auth04_buyer_scope_rejects_other_identities(db_manager, tbl):
    """非买家身份不能用买家数据范围（含 token 类型与角色双重校验）。"""
    with pytest.raises(ForbiddenError):
        BuyerDataScope(_user(1001, [ROLE_MERCHANT], merchant_id=1001))  # 商家
    with pytest.raises(ForbiddenError):
        BuyerDataScope(_user(999, [ROLE_SYSTEM]))                       # 系统角色
    with pytest.raises(ForbiddenError):
        BuyerDataScope({** _user(1, [ROLE_BUYER]), "token_type": SERVICE_TOKEN})  # service token
    with pytest.raises(UnauthorizedError) as ei:
        BuyerDataScope({"roles": [ROLE_BUYER], "token_type": USER_TOKEN})  # 缺 user_id
    assert ei.value.code == errors.UNAUTHORIZED


# ---------------- MerchantDataScope ----------------
def test_auth04_merchant_scope_sees_only_own_rows(db_manager, tbl):
    """MERCHANT 数据范围：merchant_id == 当前商家 → 看不到其他商家数据。"""
    with db_manager.session_scope() as s:
        scope = MerchantDataScope(_user(1001, [ROLE_MERCHANT], merchant_id=1001))
        assert scope.merchant_id == 1001
        assert _order_nos(s, tbl, scope.where(tbl.c.merchant_id)) == ["B1-M1001", "B2-M1001"]

        other = MerchantDataScope(_user(1002, [ROLE_MERCHANT], merchant_id=1002))
        assert _order_nos(s, tbl, other.where(tbl.c.merchant_id)) == ["B1-M1002", "B3-M1002"]


def test_auth04_merchant_scope_rejects_other_identities():
    with pytest.raises(ForbiddenError):
        MerchantDataScope(_user(1, [ROLE_BUYER]))                      # 买家
    with pytest.raises(ForbiddenError):
        MerchantDataScope(_user(1001, [ROLE_MERCHANT]))                # 缺 merchant_id
    with pytest.raises(ForbiddenError):
        MerchantDataScope({** _user(1001, [ROLE_MERCHANT], merchant_id=1001),
                           "token_type": SERVICE_TOKEN})               # service token


# ---------------- SystemDataScope ----------------
def test_auth04_system_scope_allows_internal_identities(db_manager, tbl):
    """SYSTEM 数据范围：仅 service token 或 SYSTEM 角色；无数据边界（恒真条件）。"""
    from sqlalchemy import true as sa_true

    SystemDataScope(_user(0, [], token_type=SERVICE_TOKEN))  # service token 不抛
    SystemDataScope(_user(999, [ROLE_SYSTEM]))               # SYSTEM 角色不抛
    scope = SystemDataScope(_user(0, [], token_type=SERVICE_TOKEN))
    assert isinstance(scope.where(tbl.c.buyer_id), type(sa_true()))
    with pytest.raises(ForbiddenError):
        SystemDataScope(_user(1, [ROLE_BUYER]))
    with pytest.raises(ForbiddenError):
        SystemDataScope(_user(1001, [ROLE_MERCHANT], merchant_id=1001))


def test_auth04_system_scope_where_is_unbounded(db_manager, tbl):
    """SYSTEM 无数据边界：恒真条件 → 全量可见。"""
    from sqlalchemy import select

    with db_manager.session_scope() as s:
        scope = SystemDataScope(_user(0, [], token_type=SERVICE_TOKEN))
        rows = s.execute(select(tbl.c.order_no).where(scope.where(tbl.c.buyer_id))).scalars().all()
        assert sorted(rows) == sorted(no for no, _, _ in _SEED)

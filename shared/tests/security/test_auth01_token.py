"""AUTH01 认证：JWT/Token 完整身份载荷（user_id / role / permissions / merchant_id / token_type）。"""
import time

import pytest

from shared import errors
from shared.auth import (
    SERVICE_TOKEN,
    USER_TOKEN,
    create_token,
    decode_token,
    ensure_token_type,
)
from shared.exceptions import ForbiddenError, UnauthorizedError

SECRET = "test-auth01-secret-0123456789abcdef"


def _payload(**overrides):
    p = {
        "user_id": 1,
        "username": "buyer001",
        "roles": ["BUYER"],
        "permissions": ["order:create", "order:view"],
        "merchant_id": None,
        "token_type": USER_TOKEN,
    }
    p.update(overrides)
    return p


def test_auth01_token_carries_full_identity():
    """token 必须携带：user_id / role / permissions / merchant_id / token_type。"""
    token = create_token(_payload(), SECRET, expires_in=3600)
    claims = decode_token(token, SECRET)

    assert claims["user_id"] == 1
    assert claims["username"] == "buyer001"
    assert claims["roles"] == ["BUYER"]                      # 角色
    assert claims["permissions"] == ["order:create", "order:view"]
    assert claims["merchant_id"] is None                      # 买家无商家
    assert claims["token_type"] == USER_TOKEN
    assert claims["exp"] > int(time.time())


def test_auth01_merchant_token_keeps_merchant_id():
    """商家 token 携带 merchant_id（数据隔离的依据）。"""
    token = create_token(
        _payload(user_id=1001, username="merchant001", roles=["MERCHANT"],
                 permissions=["order:view_merchant"], merchant_id=1001),
        SECRET,
    )
    claims = decode_token(token, SECRET)
    assert claims["roles"] == ["MERCHANT"]
    assert claims["merchant_id"] == 1001
    assert claims["token_type"] == USER_TOKEN


def test_auth01_expired_token_rejected():
    token = create_token(_payload(), SECRET, expires_in=-60)
    with pytest.raises(UnauthorizedError) as ei:
        decode_token(token, SECRET)
    assert ei.value.code == errors.TOKEN_EXPIRED


def test_auth01_tampered_token_rejected():
    token = create_token(_payload(), SECRET)
    with pytest.raises(UnauthorizedError) as ei:
        decode_token(token + "x", SECRET)  # 篡改签名
    assert ei.value.code == errors.TOKEN_INVALID


def test_auth01_missing_identity_fields_rejected():
    with pytest.raises(ValueError):
        create_token({"username": "x"}, SECRET)  # 缺 user_id / token_type


def test_auth01_token_type_mismatch_rejected():
    """user token 不能当 service token 用；service token 不能当 user token 用。"""
    user = _payload()
    ensure_token_type(user, USER_TOKEN)  # 不抛
    with pytest.raises(ForbiddenError) as ei:
        ensure_token_type(user, SERVICE_TOKEN)
    assert ei.value.code == errors.TOKEN_TYPE_MISMATCH

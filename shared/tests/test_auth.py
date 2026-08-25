"""Token 认证组件测试：JWT 签发/解码/过期、token 类型、权限校验、service_token。"""
import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from shared import errors
from shared.auth import (
    JWT_ALGORITHM,
    SERVICE_TOKEN,
    USER_TOKEN,
    create_token,
    decode_token,
    ensure_token_type,
    require_permissions_with,
    require_service_token,
)
from shared.exceptions import ForbiddenError, UnauthorizedError, register_exception_handlers

SECRET = "test-jwt-secret-0123456789abcdef"  # >= 32 字节，避免 HMAC 弱密钥告警


def _user_payload(**overrides):
    payload = {
        "user_id": 1,
        "username": "buyer001",
        "roles": ["BUYER"],
        "permissions": ["order:create", "order:view"],
        "merchant_id": None,
        "token_type": USER_TOKEN,
    }
    payload.update(overrides)
    return payload


# ---------------- 签发 / 解码 ----------------
def test_create_and_decode_token():
    token = create_token(_user_payload(), SECRET, expires_in=3600)
    claims = decode_token(token, SECRET)
    assert claims["user_id"] == 1
    assert claims["token_type"] == USER_TOKEN
    assert claims["exp"] > int(time.time())


def test_create_token_requires_user_id_and_type():
    with pytest.raises(ValueError):
        create_token({"username": "x"}, SECRET)


def test_decode_invalid_token():
    with pytest.raises(UnauthorizedError) as ei:
        decode_token("not.a.jwt", SECRET)
    assert ei.value.code == errors.TOKEN_INVALID


def test_decode_expired_token():
    token = create_token(_user_payload(), SECRET, expires_in=-10)  # 已过期
    with pytest.raises(UnauthorizedError) as ei:
        decode_token(token, SECRET)
    assert ei.value.code == errors.TOKEN_EXPIRED


def test_decode_wrong_secret():
    token = create_token(_user_payload(), SECRET)
    with pytest.raises(UnauthorizedError) as ei:
        decode_token(token, "wrong-secret")
    assert ei.value.code == errors.TOKEN_INVALID


def test_ensure_token_type_mismatch():
    ensure_token_type(_user_payload(), USER_TOKEN)  # 不抛
    with pytest.raises(ForbiddenError) as ei:
        ensure_token_type(_user_payload(), SERVICE_TOKEN)
    assert ei.value.code == errors.TOKEN_TYPE_MISMATCH


# ---------------- FastAPI 依赖集成 ----------------
def _make_app(secret, *perms):
    app = FastAPI()
    register_exception_handlers(app)  # 依赖抛出的 AppError 统一转 JSON 响应

    @app.get("/business/order")
    def create_order(_: dict = Depends(require_permissions_with(secret, *perms))):
        return {"ok": True}

    @app.get("/internal/job")
    def internal_job(_: str = Depends(require_service_token(_SettingsStub()))):
        return {"ok": True}

    return app


class _SettingsStub:
    service_token = "test-service-token"


def test_permissions_dependency_ok_and_forbidden():
    client = TestClient(_make_app(SECRET, "order:create"))
    token = create_token(_user_payload(), SECRET)
    assert client.get("/business/order", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    # 权限不足
    missing = create_token(_user_payload(permissions=["order:view"]), SECRET)
    r = client.get("/business/order", headers={"Authorization": f"Bearer {missing}"})
    assert r.status_code == 403
    assert r.json()["code"] == 40300
    assert "order:create" in r.json()["message"]

    # 无 token
    r = client.get("/business/order")
    assert r.status_code == 401
    assert r.json()["code"] == 40100

    # 过期 token
    expired = create_token(_user_payload(), SECRET, expires_in=-10)
    r = client.get("/business/order", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401
    assert r.json()["code"] == 40102


def test_service_token_required():
    client = TestClient(_make_app(SECRET, "order:create"))
    r = client.get("/internal/job")
    assert r.status_code == 403
    assert r.json()["code"] == 40301
    r = client.get("/internal/job", headers={"X-Service-Token": "test-service-token"})
    assert r.status_code == 200
    # 用户 JWT 不能当 service_token 用
    token = create_token(_user_payload(), SECRET)
    r = client.get("/internal/job", headers={"X-Service-Token": token})
    assert r.status_code == 403

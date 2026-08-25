"""统一响应 + 错误码 + 异常处理器 单元测试。"""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared import errors
from shared.exceptions import (
    AppError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    register_exception_handlers,
)
from shared.middleware import RequestIDMiddleware
from shared.response import error, success


def test_success_response_shape():
    body = success(data={"a": 1})
    assert body == {"code": 0, "message": "ok", "data": {"a": 1}, "request_id": None}


def test_error_response_shape():
    body = error(errors.NOT_FOUND, "资源不存在")
    assert body["code"] == 40400
    assert body["data"] is None
    assert body["request_id"] is None


def test_app_error_carries_err_code():
    exc = NotFoundError()
    assert exc.code == 40400
    assert exc.http_status == 404

    exc = ConflictError("库存不足", code=errors.INSUFFICIENT_STOCK)
    assert exc.code == 40910
    assert exc.message == "库存不足"

    exc = UnauthorizedError(code=errors.TOKEN_EXPIRED)
    assert exc.code == 40102
    assert exc.message == UnauthorizedError.message  # 未传 message 时保留类默认


def _make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    register_exception_handlers(app)

    @app.get("/ok")
    def ok():
        return success({"status": "ok"})

    @app.get("/bad-request")
    def bad():
        raise BadRequestError("参数不合法")

    @app.get("/conflict")
    def conflict():
        raise ConflictError("库存不足", code=errors.INSUFFICIENT_STOCK)

    @app.get("/internal")
    def internal():
        raise AppError("业务异常，未细分")

    return app


def test_handlers_unified_structure():
    client = TestClient(_make_app())

    r = client.get("/ok")
    assert r.status_code == 200 and r.json()["code"] == 0

    r = client.get("/bad-request")
    assert r.status_code == 400
    assert r.json()["code"] == 40000
    assert r.json()["message"] == "参数不合法"

    r = client.get("/conflict")
    assert r.status_code == 409
    assert r.json()["code"] == 40910

    # 未细分业务异常：HTTP 500 + 50000（业务主动抛的 AppError 回显其 message）
    r = client.get("/internal")
    assert r.status_code == 500
    assert r.json()["code"] == 50000
    assert r.json()["message"] == "业务异常，未细分"

    # 参数校验失败 -> 40001
    client = TestClient(_make_app())

    @client.app.get("/validate")
    def validate(x: int):
        return success(x)

    r = client.get("/validate?x=abc")
    assert r.status_code == 400
    assert r.json()["code"] == 40001

    # 路由未命中 -> 40400
    r = client.get("/not-exist")
    assert r.status_code == 404
    assert r.json()["code"] == 40400
    assert r.json()["request_id"]

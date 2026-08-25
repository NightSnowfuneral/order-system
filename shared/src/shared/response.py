"""统一 API 响应结构。

成功：{"code": 0, "message": "ok", "data": ..., "request_id": "..."}
失败：{"code": <HTTP状态码>, "message": <错误描述>, "data": null, "request_id": "..."}
"""
from typing import Any

from fastapi import Request


def success(data: Any = None, message: str = "ok", request: Request | None = None) -> dict:
    """构造成功响应体（统一结构，业务阶段使用）。"""
    return {
        "code": 0,
        "message": message,
        "data": data,
        "request_id": getattr(request.state, "request_id", None) if request else None,
    }


def error(code: int, message: str, request: Request | None = None) -> dict:
    """构造失败响应体。"""
    return {
        "code": code,
        "message": message,
        "data": None,
        "request_id": getattr(request.state, "request_id", None) if request else None,
    }

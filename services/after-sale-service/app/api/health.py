"""健康检查端点：GET /health。"""
from fastapi import APIRouter, Request

from shared.config import get_settings
from shared.response import success

settings = get_settings("after-sale-service")

router = APIRouter(tags=["health"])


@router.get("/health", summary="健康检查")
async def health(request: Request) -> dict:
    return success(
        data={"status": "ok", "service": settings.app_name, "version": settings.app_version},
        request=request,
    )

"""下游服务客户端：order-service / payment-service 内部端点（SYSTEM 身份自签）。

F09 编排依赖：
- get_order：校验订单归属/状态/明细（order:view）
- enter_refunding：审核通过/确认收货时订单迁移 REFUNDING（order:refund）
- refund_payment：执行退款（payment:refund）——after_sale_no 幂等
测试中用依赖覆盖注入假客户端，真实 HTTP 不在测试中出现。
"""
from decimal import Decimal
from typing import Any

import httpx

from shared.auth import USER_TOKEN, create_token
from shared.security import PERM

SYSTEM_USER_ID = 999  # 内部服务身份（与 order/payment-service 约定一致）

# 下游调用所需权限（同一自签 token 携带；各端点仍按各自权限收窄校验）
_SYSTEM_PERMISSIONS = [PERM.ORDER_VIEW, PERM.ORDER_REFUND, PERM.PAYMENT_REFUND]


class DownstreamError(Exception):
    """下游服务调用失败（网络错误 / 非 200），携带可透传的状态码与业务码。"""

    def __init__(self, message: str, status_code: int = 503, code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class ServiceClient:
    """order/payment 服务客户端（SYSTEM 自签 token + REST 内部端点）。"""

    def __init__(
        self,
        order_service_url: str,
        payment_service_url: str,
        jwt_secret: str,
        timeout: float = 3.0,
    ) -> None:
        self.order_service_url = order_service_url.rstrip("/")
        self.payment_service_url = payment_service_url.rstrip("/")
        self.jwt_secret = jwt_secret
        self.timeout = timeout
        # 共享 keep-alive 连接池（httpx.Client 线程安全）：Windows Docker 网络栈
        # 下每请求新建 TCP 约 3s/连接，复用后建连成本消失（仅网络层优化）。
        self._client = httpx.Client(timeout=timeout)
        self._headers = {"Authorization": f"Bearer {self._system_token()}"}

    # ---------------- SYSTEM 身份（与各服务共用 jwt_secret） ----------------
    def _system_token(self) -> str:
        return create_token(
            {
                "user_id": SYSTEM_USER_ID,
                "username": "after-sale-service",
                "roles": ["SYSTEM"],
                "permissions": _SYSTEM_PERMISSIONS,
                "merchant_id": None,
                "token_type": USER_TOKEN,
            },
            self.jwt_secret,
        )

    # ---------------- order-service ----------------
    def get_order(self, order_no: str) -> dict:
        """查询订单只读快照（含 items 明细，F09 计算退款/回补）：order 内部端点。"""
        return self._request("GET", self.order_service_url,
                             f"/api/v1/internal/orders/{order_no}")

    def enter_refunding(self, order_no: str, after_sale_no: str, sale_type: str) -> dict:
        """订单迁移 REFUNDING（幂等：已 REFUNDING 直接返回）：审核通过/确认收货时调用。"""
        return self._request("POST", self.order_service_url,
                             f"/api/v1/internal/orders/{order_no}/refunding",
                             json={"after_sale_no": after_sale_no, "type": sale_type})

    # ---------------- payment-service ----------------
    def refund_payment(self, order_no: str, after_sale_no: str, amount: Decimal) -> dict:
        """执行退款（幂等：同一 after_sale_no 只退一次）：payment 内部端点。"""
        return self._request(
            "POST", self.payment_service_url, "/api/v1/internal/payments/refund",
            json={
                "order_no": order_no,
                "after_sale_no": after_sale_no,
                "amount": str(amount),
            },
        )

    # ---------------- 公共 ----------------
    def _request(self, method: str, base_url: str, path: str, json: dict | None = None) -> dict:
        try:
            resp = self._client.request(
                method, f"{base_url}{path}", headers=self._headers, json=json,
            )
        except httpx.HTTPError as exc:
            raise DownstreamError(f"下游服务不可用: {exc}") from exc
        if resp.status_code >= 400:
            code = None
            try:
                code = resp.json().get("code")
            except ValueError:
                pass
            raise DownstreamError(
                f"下游服务返回 {resp.status_code}", status_code=resp.status_code, code=code,
            )
        return resp.json()["data"]

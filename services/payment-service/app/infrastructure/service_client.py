"""下游服务客户端：order-service 内部端点（SYSTEM 身份，共享 jwt_secret 自签）。

payment-service 需要 order 只读数据（创建支付/回调时验证订单状态与金额），
调用 order 内部端点 GET /api/v1/internal/orders/{order_no}（order:view，SYSTEM 专属）。
测试中用依赖覆盖注入假客户端，真实 HTTP 不在测试中出现。
"""
from typing import Any

import httpx

from shared.auth import USER_TOKEN, create_token
from shared.security import PERM

SYSTEM_USER_ID = 999  # 内部服务身份（与 order-service 约定一致）


class DownstreamError(Exception):
    """下游服务调用失败（网络错误 / 非 200），携带可透传的状态码与业务码。"""

    def __init__(self, message: str, status_code: int = 503, code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class ServiceClient:
    """order-service 只读客户端（SYSTEM 自签 token + REST 内部端点）。"""

    def __init__(
        self,
        order_service_url: str,
        jwt_secret: str,
        timeout: float = 3.0,
    ) -> None:
        self.order_service_url = order_service_url.rstrip("/")
        self.jwt_secret = jwt_secret
        self.timeout = timeout
        # 共享 keep-alive 连接池（httpx.Client 线程安全）：Windows Docker 网络栈
        # 下每请求新建 TCP 约 3s/连接，复用后建连成本消失（仅网络层优化）。
        self._client = httpx.Client(timeout=timeout)
        self._headers = {"Authorization": f"Bearer {self._system_token()}"}

    # ---------------- SYSTEM 身份（与 order-service 共用 jwt_secret） ----------------
    def _system_token(self) -> str:
        return create_token(
            {
                "user_id": SYSTEM_USER_ID,
                "username": "payment-service",
                "roles": ["SYSTEM"],
                "permissions": [PERM.ORDER_VIEW],
                "merchant_id": None,
                "token_type": USER_TOKEN,
            },
            self.jwt_secret,
        )

    # ---------------- 下游调用 ----------------
    def get_order(self, order_no: str) -> dict:
        """查询订单只读快照（order 内部端点）：order_no/status/user_id/total_amount/merchant_id。"""
        return self._request("GET", f"/api/v1/internal/orders/{order_no}")

    def _request(self, method: str, path: str) -> dict:
        try:
            resp = self._client.request(
                method, f"{self.order_service_url}{path}", headers=self._headers,
            )
        except httpx.HTTPError as exc:
            raise DownstreamError(f"order-service 不可用: {exc}") from exc
        if resp.status_code >= 400:
            code = None
            try:
                code = resp.json().get("code")
            except ValueError:
                pass
            raise DownstreamError(
                f"order-service 返回 {resp.status_code}", status_code=resp.status_code, code=code,
            )
        return resp.json()["data"]

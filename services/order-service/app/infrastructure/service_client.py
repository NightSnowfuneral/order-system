"""跨服务 HTTP 客户端（product-service / inventory-service / logistics-service）。

身份：order-service 用共享 jwt_secret 自签 SYSTEM 角色 token
（permissions: product:view / inventory:reserve / inventory:release /
logistics:create / logistics:view），只调用各服务内部端点；
与 gateway 签发的用户 token 相互独立。

错误约定：网络/超时/5xx 抛 DownstreamError(503)；下游业务错误
（40910 库存不足 / 40400 不存在等）将下游 code/message 透传，由
Application Service 层映射为统一业务异常。
"""
import httpx

from shared.auth import USER_TOKEN, create_token
from shared.security import PERM, ROLE_SYSTEM

SYSTEM_USER_ID = 999  # 内部系统身份标识（仅签名使用，无 DB 依赖）


class DownstreamError(Exception):
    """下游服务调用失败（网络/超时/5xx/业务码透传）。"""

    def __init__(self, message: str, status_code: int = 503, code: int | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code  # 下游 HTTP 状态
        self.code = code                # 下游业务错误码（如 40910）


class ServiceClient:
    """product / inventory / logistics 内部端点客户端（可被测试替换为假实现）。"""

    def __init__(self, product_service_url: str, inventory_service_url: str,
                 logistics_service_url: str, jwt_secret: str,
                 timeout: float = 3.0) -> None:
        self._product_url = product_service_url.rstrip("/")
        self._inventory_url = inventory_service_url.rstrip("/")
        self._logistics_url = logistics_service_url.rstrip("/")
        self._timeout = timeout
        # 共享 keep-alive 连接池（httpx.Client 线程安全）：
        # 每次调用新建 TCP 在 Windows Docker 网络栈下约 3s/连接，是下单链路
        # 主要延迟来源；复用连接后建连成本消失（仅网络层优化，业务语义不变）。
        self._client = httpx.Client(timeout=timeout)
        self._headers = {"Authorization": f"Bearer {self._system_token(jwt_secret)}"}

    @staticmethod
    def _system_token(jwt_secret: str) -> str:
        """自签 SYSTEM 身份 token（内部端点专用，与用户 token 隔离）。"""
        return create_token(
            {"user_id": SYSTEM_USER_ID, "username": "order-service",
             "roles": [ROLE_SYSTEM],
             "permissions": [PERM.PRODUCT_VIEW, PERM.INVENTORY_RESERVE,
                             PERM.INVENTORY_RELEASE, PERM.LOGISTICS_CREATE,
                             PERM.LOGISTICS_VIEW],
             "token_type": USER_TOKEN},
            jwt_secret,
        )

    # ---------------- product-service ----------------
    def get_sku(self, sku_id: int) -> dict:
        """SKU + 所属 SPU 快照（校验存在性/可购买性/商家归属）。"""
        return self._request("GET", f"{self._product_url}/api/v1/internal/skus/{sku_id}")

    # ---------------- inventory-service（内部端点，幂等） ----------------
    def occupy(self, sku_id: int, order_no: str, quantity: int) -> dict:
        """库存预占（下单）。"""
        return self._request(
            "POST", f"{self._inventory_url}/api/v1/internal/inventory/{sku_id}/occupy",
            json={"order_no": order_no, "quantity": quantity},
        )

    def release(self, sku_id: int, order_no: str, quantity: int) -> dict:
        """库存释放（取消/超时/创建补偿），幂等。"""
        return self._request(
            "POST", f"{self._inventory_url}/api/v1/internal/inventory/{sku_id}/release",
            json={"order_no": order_no, "quantity": quantity},
        )

    # ---------------- logistics-service（内部端点，需求 5.5 F06） ----------------
    def create_shipment(self, order_no: str, carrier: str, tracking_no: str,
                        merchant_id: int) -> dict:
        """创建物流单（发货前置）：order_no 唯一幂等（重复发货返回已有物流单）。"""
        return self._request(
            "POST", f"{self._logistics_url}/api/v1/internal/shipments",
            json={"order_no": order_no, "carrier": carrier, "tracking_no": tracking_no,
                  "merchant_id": merchant_id},
        )

    def get_shipment(self, order_no: str) -> dict | None:
        """查询物流单（订单详情聚合物流）：未发货返回 None（data=null 语义保留）。"""
        body = self._request_raw(
            "GET", f"{self._logistics_url}/api/v1/internal/shipments/{order_no}",
        )
        return body.get("data")

    # ---------------- 内部 ----------------
    def _request(self, method: str, url: str, json: dict | None = None) -> dict:
        body = self._request_raw(method, url, json=json)
        return body.get("data") or {}

    def _request_raw(self, method: str, url: str, json: dict | None = None) -> dict:
        """请求并返回完整响应体（data 可为 null 的场景用此方法取原始值）。"""
        try:
            resp = self._client.request(method, url, json=json, headers=self._headers)
        except httpx.HTTPError as exc:
            raise DownstreamError(
                f"下游服务不可用: {url} ({exc.__class__.__name__})") from None
        if resp.status_code >= 400:
            try:
                body = resp.json()
                code = body.get("code")
                message = body.get("message") or f"下游返回 {resp.status_code}"
            except Exception:
                code, message = None, f"下游返回 {resp.status_code}"
            raise DownstreamError(message, status_code=resp.status_code, code=code)
        return resp.json()

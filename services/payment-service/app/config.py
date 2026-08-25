"""payment-service 配置：共享基类 + 下游服务地址 + 回调签名密钥。

服务边界（阶段0 规则）：payment-service 通过 REST 调 order-service 内部端点
（创建支付时验证订单 / 回调时验证订单状态），支付结果事件经 Outbox →
RabbitMQ 由 order-service 消费（PENDING_PAYMENT → PENDING_SHIPMENT）。
"""
from shared.config import BaseServiceSettings


class PaymentSettings(BaseServiceSettings):
    """支付服务配置。"""

    # 下游服务地址（pydantic-settings 按字段名读环境变量）
    order_service_url: str = "http://127.0.0.1:8003"
    # 下游调用超时（秒）
    downstream_timeout: float = 3.0
    # 模拟第三方回调签名密钥（验签/签名共用）
    callback_sign_secret: str = "dev-callback-sign-secret"
    # RabbitMQ：支付事件队列（order-service 消费 PaymentSucceeded）
    payment_event_queue: str = "payment.succeeded"
    # Outbox relay 轮询间隔（秒）
    relay_interval_seconds: float = 1.0
    # Outbox Relay 后台线程开关（测试关闭，生产开启）
    enable_relay: bool = True


def get_settings() -> PaymentSettings:
    """支付服务设置（环境变量优先，测试通过 conftest 注入）。"""
    return PaymentSettings(app_name="payment-service")

"""order-service 配置：共享基类 + 下游服务地址（服务间 REST 调用）。

服务边界（阶段0 规则）：order-service 只能通过 REST + RabbitMQ 与其他服务通信，
禁止跨库数据库访问 —— 下游服务地址由环境变量注入（PRODUCT_SERVICE_URL /
INVENTORY_SERVICE_URL），测试中不启动真实下游，由 ServiceClient 假实现替换。
"""
from shared.config import BaseServiceSettings


class OrderSettings(BaseServiceSettings):
    """订单服务配置。"""

    # 下游服务地址（pydantic-settings 按字段名读环境变量）
    product_service_url: str = "http://127.0.0.1:8001"
    inventory_service_url: str = "http://127.0.0.1:8002"
    logistics_service_url: str = "http://127.0.0.1:8005"
    # 下游调用超时（秒）
    downstream_timeout: float = 3.0
    # RabbitMQ：消费 payment-service 的 PaymentSucceeded 事件（支付成功推进订单）
    payment_event_queue: str = "payment.succeeded"
    # RabbitMQ：OrderShipped 事件发布目标队列（inventory-service 消费，F06）
    ship_event_queue: str = "order.shipped"
    # RabbitMQ：消费 after-sale-service 的退款完成事件（F09：REFUNDING → CLOSED）
    after_sale_refund_queue: str = "refund.completed"
    # Outbox relay 轮询间隔（秒）
    relay_interval_seconds: float = 1.0
    # Outbox Relay 后台线程开关（测试关闭，生产开启）
    enable_relay: bool = True
    # 支付事件消费者后台线程开关（测试关闭，生产开启）
    enable_consumer: bool = True
    # 定时任务（F08）：发货超过多少天自动确认收货
    auto_confirm_days: int = 7
    # 定时任务调度间隔（秒）
    job_interval_seconds: float = 60.0
    # 定时任务调度器后台线程开关（测试关闭，生产开启；手动触发 API 不受影响）
    enable_scheduler: bool = True


def get_settings() -> OrderSettings:
    """订单服务设置（环境变量优先，测试通过 conftest 注入）。"""
    return OrderSettings(app_name="order-service")

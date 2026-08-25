"""after-sale-service 配置：共享基类 + 下游服务地址（服务间 REST 调用）。

服务边界（阶段0 规则）：after-sale-service 只能通过 REST + RabbitMQ 与其他服务通信，
禁止跨库数据库访问 —— 下游服务地址由环境变量注入（ORDER_SERVICE_URL /
PAYMENT_SERVICE_URL），测试中由 ServiceClient 假实现替换。
"""
from shared.config import BaseServiceSettings


class AfterSaleSettings(BaseServiceSettings):
    """售后服务配置。"""

    # 下游服务地址（pydantic-settings 按字段名读环境变量）
    order_service_url: str = "http://127.0.0.1:8003"
    payment_service_url: str = "http://127.0.0.1:8004"
    # 下游调用超时（秒）
    downstream_timeout: float = 3.0
    # RabbitMQ：退款完成事件发布目标队列
    #  - RefundCompleted → order-service 消费（REFUNDING → CLOSED）
    #  - after_sale.inventory_refund → inventory-service 消费（库存回补）
    refunded_event_queue: str = "refund.completed"
    inventory_refund_queue: str = "after_sale.inventory_refund"
    # Outbox relay 轮询间隔（秒）
    relay_interval_seconds: float = 1.0
    # Outbox Relay 后台线程开关（测试关闭，生产开启）
    enable_relay: bool = True
    # 退款重试调度器：REFUNDING 停留超过该延迟（秒）即自动重试退款
    refund_retry_delay_seconds: float = 300.0
    # 定时任务调度间隔（秒）
    job_interval_seconds: float = 60.0
    # 定时任务调度器后台线程开关（测试关闭，生产开启；手动触发 API 不受影响）
    enable_scheduler: bool = True


def get_settings() -> AfterSaleSettings:
    """售后服务设置（环境变量优先，测试通过 conftest 注入）。"""
    return AfterSaleSettings(app_name="after-sale-service")

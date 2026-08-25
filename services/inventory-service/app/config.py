"""inventory-service 配置：共享基类 + RabbitMQ 消费者开关。"""
from shared.config import BaseServiceSettings


class InventorySettings(BaseServiceSettings):
    """库存服务配置。"""

    # RabbitMQ：消费 order-service 的 OrderShipped 事件（发货 → 库存确认扣减，F06）
    order_event_queue: str = "order.shipped"
    # RabbitMQ：消费 after-sale-service 的退款完成事件（F09：仅退释放锁定 / 退返已售回补）
    after_sale_refund_queue: str = "after_sale.inventory_refund"
    # 事件消费者后台线程开关（测试关闭，生产开启）
    enable_consumer: bool = True
    # Outbox Relay：InventoryReleased 事件发布目标队列（C-8，暂无消费者，仅留审计）
    released_event_queue: str = "inventory.released"
    # Outbox relay 轮询间隔（秒）
    relay_interval_seconds: float = 1.0
    # Outbox Relay 后台线程开关（测试关闭，生产开启）
    enable_relay: bool = True


def get_settings() -> InventorySettings:
    """库存服务设置（环境变量优先，测试通过 conftest 注入）。"""
    return InventorySettings(app_name="inventory-service")

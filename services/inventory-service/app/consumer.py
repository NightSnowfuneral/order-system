"""OrderShipped 事件消费者（需求 5.5 F06）：发货 → 库存确认扣减。

幂等：confirm 以 order_no+sku_id+confirm 为幂等键（日志预查 + biz_key 唯一约束
兜底，见 docs/inventory-flow.md），同一事件重复投递不会重复扣减；
confirm 内部按明细逐条原子 UPDATE（locked → sold），任一条失败该事件
进入 RabbitMQ 重试 → DLQ 留痕。
"""
from app.application.inventory_service import InventoryService
from app.infrastructure.db import db
from app.schemas.inventory import ConfirmRequest, RefundRequest, ReleaseRequest
from shared.logging_config import logger

# 消费者内部身份（仅用于状态日志 operator 字段，无 DB 引用）
SYSTEM_USER = {"user_id": 999, "username": "inventory-service", "roles": ["SYSTEM"],
               "permissions": [], "merchant_id": None}

# 售后类型（与 after-sale-service 约定，跨服务不共享代码，独立声明）
TYPE_REFUND_ONLY = "REFUND_ONLY"      # 仅退款：释放锁定库存（locked → available）
TYPE_RETURN_REFUND = "RETURN_REFUND"  # 退货退款：已售回补（sold → available）


def handle_order_shipped(message: dict) -> None:
    """消费 OrderShipped：逐 SKU 确认扣减（locked → sold），幂等可重入。"""
    payload = message.get("payload") or {}
    order_no = payload.get("order_no")
    items = payload.get("items") or []
    if not order_no or not items:
        raise ValueError(f"OrderShipped payload 缺失 order_no/items: {payload}")

    with db.session_scope() as session:
        service = InventoryService(session)
        for item in items:
            service.confirm(
                SYSTEM_USER,
                int(item["sku_id"]),
                ConfirmRequest(order_no=order_no, quantity=int(item["quantity"])),
            )
    logger.info("OrderShipped 库存确认完成 order_no=%s sku 数=%d", order_no, len(items))


def handle_after_sale_refund(message: dict) -> None:
    """消费 after_sale.inventory_refund → 库存回补（F09），逐 SKU 幂等可重入。

    - REFUND_ONLY：release（锁定库存释放，locked → available，复用取消幂等链路）
    - RETURN_REFUND：refund（已售回补，sold → available，after_sale_no+sku_id+refund 幂等）
    任一 SKU 失败 → 异常上抛 → RabbitMQ 重试 → DLQ 留痕（不会部分成功不回补）。
    """
    payload = message.get("payload") or {}
    after_sale_no = payload.get("after_sale_no")
    order_no = payload.get("order_no")
    sale_type = payload.get("type")
    items = payload.get("items") or []
    if not after_sale_no or not order_no or not sale_type or not items:
        raise ValueError(f"after_sale.inventory_refund payload 缺失: {payload}")

    with db.session_scope() as session:
        service = InventoryService(session)
        for item in items:
            sku_id = int(item["sku_id"])
            quantity = int(item["quantity"])
            if sale_type == TYPE_REFUND_ONLY:
                service.release(
                    SYSTEM_USER, sku_id,
                    ReleaseRequest(order_no=order_no, quantity=quantity),
                )
            elif sale_type == TYPE_RETURN_REFUND:
                service.refund(
                    SYSTEM_USER, sku_id,
                    RefundRequest(after_sale_no=after_sale_no, order_no=order_no,
                                  quantity=quantity),
                )
            else:
                raise ValueError(f"未知售后类型: {sale_type}")
    logger.info("售后库存回补完成 after_sale_no=%s type=%s sku 数=%d",
                after_sale_no, sale_type, len(items))

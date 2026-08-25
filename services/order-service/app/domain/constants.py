"""订单域常量与领域规则（纯函数，不依赖基础设施）。

状态机全表见 docs/order-flow.md；本文件只声明状态常量与编号生成。
"""
import uuid
from datetime import timedelta

from shared import errors
from shared.db import utcnow
from shared.exceptions import BadRequestError

# 待支付订单超时时间（分钟）——超时由 SYSTEM 定时任务取消
ORDER_EXPIRE_MINUTES = 30

# ---------------- 状态常量 ----------------
PENDING_PAYMENT = "PENDING_PAYMENT"
PENDING_SHIPMENT = "PENDING_SHIPMENT"
SHIPPED = "SHIPPED"
COMPLETED = "COMPLETED"
CANCELLED = "CANCELLED"
REFUNDING = "REFUNDING"
CLOSED = "CLOSED"
ORDER_STATUSES = (PENDING_PAYMENT, PENDING_SHIPMENT, SHIPPED, COMPLETED,
                  CANCELLED, REFUNDING, CLOSED)

# 状态日志操作者类型（order_status_logs.operator_type）
OPERATOR_USER = "USER"
OPERATOR_MERCHANT = "MERCHANT"
OPERATOR_SYSTEM = "SYSTEM"

# 商品可购买状态（与 product-service 的 SKU/SPU 状态一致；跨服务不共享代码，独立声明）
SKU_ON_SALE = "ON_SALE"


def new_order_no() -> str:
    """生成订单号：SO + 日期 + 随机（唯一索引兜底，冲突重试由上层处理）。"""
    return f"SO{utcnow().strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:8].upper()}"


def order_expire_at() -> object:
    """订单过期时间：创建 + ORDER_EXPIRE_MINUTES（UTC naive）。"""
    return utcnow() + timedelta(minutes=ORDER_EXPIRE_MINUTES)


def assert_items_unique(items: list) -> None:
    """同一订单内 SKU 不允许重复（合并数量应在下单前由客户端完成）。"""
    seen: set[int] = set()
    for item in items:
        if item.sku_id in seen:
            raise BadRequestError(f"订单内 SKU 重复: {item.sku_id}", code=errors.BAD_REQUEST)
        seen.add(item.sku_id)

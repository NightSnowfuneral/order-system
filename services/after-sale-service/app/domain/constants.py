"""售后域常量（after_sale_db）：状态 / 类型 / 售后单号。

状态机（docs/after-sale-flow.md / 需求 5.5）：
PENDING_REVIEW → REVIEW_REJECTED（终态，可重新申请）
               → REVIEW_PASSED →（仅退款）REFUNDING → COMPLETED（终态）
                              →（退货退款）RETURN_SHIPPED → REFUNDING → COMPLETED（终态）

类型：
- REFUND_ONLY    仅退款：订单 PENDING_SHIPMENT 可申请，全额退款=订单总额，
                 库存回补=释放锁定（locked → available，与取消同一幂等链路）
- RETURN_REFUND  退货退款：订单 SHIPPED/COMPLETED 可申请，按 order_item 明细
                 退货（部分退货按明细维度允许），已售回补（sold → available）
"""
import uuid

from shared.db import utcnow

# ---------------- 售后状态（after_sales.status） ----------------
PENDING_REVIEW = "PENDING_REVIEW"      # 待商家审核
REVIEW_PASSED = "REVIEW_PASSED"        # 审核通过（仅退款：立即进入退款；退货退款：等买家填物流）
REVIEW_REJECTED = "REVIEW_REJECTED"    # 审核驳回（终态，可重新申请）
RETURN_SHIPPED = "RETURN_SHIPPED"      # 买家已填退货物流（退货退款）
REFUNDING = "REFUNDING"                # 退款执行中（order 已 REFUNDING，等待退款成功）
COMPLETED = "COMPLETED"                # 退款完成（终态）

# 终态集合：终态售后可重新申请（uk_aftersale_active 按状态区分）
TERMINAL_STATUSES = frozenset({REVIEW_REJECTED, COMPLETED})
# 进行中状态集合（每订单每类型最多一条）
ACTIVE_STATUSES = frozenset({PENDING_REVIEW, REVIEW_PASSED, RETURN_SHIPPED, REFUNDING})

# ---------------- 售后类型（after_sales.type） ----------------
REFUND_ONLY = "REFUND_ONLY"
RETURN_REFUND = "RETURN_REFUND"
AFTER_SALE_TYPES = (REFUND_ONLY, RETURN_REFUND)

# ---------------- 操作人类别（after_sale_logs.operator_type） ----------------
OPERATOR_USER = "USER"          # 买家
OPERATOR_MERCHANT = "MERCHANT"  # 商家
OPERATOR_SYSTEM = "SYSTEM"      # 系统（异步退款/消息处理）

# ---------------- 订单状态（逻辑引用 order 域；跨服务不共享代码，独立声明） ----------------
ORDER_PENDING_SHIPMENT = "PENDING_SHIPMENT"  # 仅退款可申请
ORDER_SHIPPED = "SHIPPED"                     # 退货退款可申请
ORDER_COMPLETED = "COMPLETED"                 # 退货退款可申请
# 仅退款合法订单状态：已支付未发货
REFUND_ONLY_ORDER_STATUSES = (ORDER_PENDING_SHIPMENT,)
# 退货退款合法订单状态：已发货（含已确认收货）
RETURN_REFUND_ORDER_STATUSES = (ORDER_SHIPPED, ORDER_COMPLETED)


def new_after_sale_no() -> str:
    """生成售后单号：AS + 时间戳 + 随机段（与订单号同风格）。"""
    return f"AS{utcnow():%Y%m%d%H%M%S}{uuid.uuid4().hex[:8].upper()}"

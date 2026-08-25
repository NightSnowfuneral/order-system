"""库存域常量与领域规则（纯函数，不依赖基础设施）。

并发红线（docs/inventory-flow.md）：
- 预占/释放/确认/盘点全部走单条原子 UPDATE（WHERE 带可用量条件），
  禁止 SELECT 库存 → Python 判断 → UPDATE 的非原子窗口
- 预占记录状态机：RESERVED → CONFIRMED / RELEASED（互斥终态，防重复释放/确认）
"""
from shared import errors
from shared.exceptions import BadRequestError

# ---------------- 库存分量 ----------------
AVAILABLE = "available"
LOCKED = "locked"
SOLD = "sold"

# ---------------- 预占记录状态机 ----------------
RESERVATION_RESERVED = "RESERVED"    # 已预占（锁定中）
RESERVATION_CONFIRMED = "CONFIRMED"  # 已确认扣减（locked → sold）
RESERVATION_RELEASED = "RELEASED"    # 已释放（locked → available）
RESERVATION_STATUSES = (RESERVATION_RESERVED, RESERVATION_CONFIRMED, RESERVATION_RELEASED)

# ---------------- 流水操作类型 ----------------
LOG_RESERVE = "occupy"     # 预占（与 docs/inventory-flow.md op_type 体系一致）
LOG_RELEASE = "release"
LOG_CONFIRM = "confirm"
LOG_ADJUST = "adjust"
LOG_REFUND = "refund"      # 售后退货回补（F09：已售 sold → 可售 available）


def assert_biz_no(biz_no: str | None) -> None:
    """退款幂等键组成部分：售后单号必填（after_sale_no+sku_id+refund）。"""
    if not biz_no or not biz_no.strip():
        raise BadRequestError("业务单号（after_sale_no）必填", code=errors.BAD_REQUEST)


def assert_positive_quantity(quantity: int) -> None:
    """预占/释放/确认数量必须为正整数。"""
    if quantity is None or not isinstance(quantity, int) or quantity <= 0:
        raise BadRequestError("库存变动数量必须为正整数", code=errors.BAD_REQUEST)


def assert_delta_not_zero(delta: int) -> None:
    """盘点调整量不能为 0（0 无意义，防止空日志）。"""
    if delta is None or not isinstance(delta, int) or delta == 0:
        raise BadRequestError("盘点调整量不能为 0", code=errors.BAD_REQUEST)


def assert_order_no(order_no: str | None) -> None:
    """幂等键组成部分：业务单号必填。"""
    if not order_no or not order_no.strip():
        raise BadRequestError("业务单号（order_no）必填", code=errors.BAD_REQUEST)

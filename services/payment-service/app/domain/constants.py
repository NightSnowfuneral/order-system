"""支付域常量（payment_db）：状态 / 渠道 / 支付单号 / 签名规范。

模拟支付（需求 5.4）：不接真实第三方，签名 = HMAC-SHA256 本地校验。
"""
import uuid
from datetime import timedelta

from shared.db import utcnow

# ---------------- 支付状态（payments.status） ----------------
PENDING = "PENDING"      # 待支付（已创建，等待回调）
SUCCESS = "SUCCESS"      # 支付成功
FAILED = "FAILED"        # 支付失败（终态，可重新发起支付）
REFUNDED = "REFUNDED"    # 已全额退款（F09：SUCCESS 的终态出口，不可再操作）

# ---------------- 退款状态（payment_refunds.status） ----------------
REFUND_STATUSES = ("PENDING", "SUCCESS")  # 退款单状态（本系统同步执行，仅留 SUCCESS 记录）

# ---------------- 支付渠道（payments.method） ----------------
PAYMENT_METHODS = ("wechat", "alipay", "bankcard")  # 微信 / 支付宝 / 银行卡

# ---------------- 回调结果（模拟第三方通知 result 字段） ----------------
RESULT_SUCCESS = "success"
RESULT_FAILED = "failed"
CALLBACK_RESULTS = (RESULT_SUCCESS, RESULT_FAILED)

# 回调签名时间窗（秒）：防重放，模拟第三方时间戳校验
CALLBACK_TIMESTAMP_WINDOW = 300


def new_payment_no() -> str:
    """生成支付单号：PAY + 时间戳 + 随机段（与订单号同风格）。"""
    return f"PAY{utcnow():%Y%m%d%H%M%S}{uuid.uuid4().hex[:8].upper()}"


def build_callback_payload(
    payment_no: str,
    trade_no: str,
    amount: str,
    result: str,
    timestamp: int,
) -> str:
    """签名规范串：payment_no|trade_no|amount|result|timestamp。"""
    return "|".join((payment_no, trade_no, amount, result, str(timestamp)))


def expire_hint() -> str:
    """支付窗口提示（与订单 30 分钟超时对齐，文档用）。"""
    return f"请在 {ORDER_PAY_WINDOW_MINUTES} 分钟内完成支付"

ORDER_PAY_WINDOW_MINUTES = 30
ORDER_PAY_WINDOW = timedelta(minutes=ORDER_PAY_WINDOW_MINUTES)

"""支付模块 Pydantic v2 Schema（需求 5.4 模拟支付）。

金额约定（与 order-service 一致）：Decimal / DECIMAL(10,2)，响应序列化为字符串。
"""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.domain.constants import CALLBACK_RESULTS, PAYMENT_METHODS


# ---------------- 请求 ----------------
class PaymentCreateRequest(BaseModel):
    """发起支付：订单号 + 渠道 + 金额（金额由服务端与订单核对，防篡改）。"""

    order_no: str = Field(min_length=1, max_length=64, description="订单号")
    method: Literal[*PAYMENT_METHODS]  # type: ignore[valid-type]  # noqa: E501
    amount: Decimal = Field(gt=0, description="支付金额（必须与订单总额一致）")


class PaymentRefundRequest(BaseModel):
    """退款请求（F09 售后内部端点）：after_sale_no 为退款幂等键（同一售后单只退一次）。

    payment_no 可选：缺省时按 order_no 解析该订单唯一的 SUCCESS 支付单
    （本系统订单支付成功后即锁定，退款完成后订单关闭，不存在多笔可退支付单）。
    """

    payment_no: str | None = Field(default=None, max_length=64, description="支付单号（缺省按订单解析）")
    order_no: str = Field(min_length=1, max_length=64, description="订单号")
    after_sale_no: str = Field(min_length=1, max_length=64, description="售后单号（退款幂等键）")
    amount: Decimal = Field(gt=0, description="退款金额（全额，须 ≤ 可退余额）")


class PaymentCallbackRequest(BaseModel):
    """模拟第三方回调：支付单号 + 渠道流水号 + 结果 + 签名。

    callback_id 为回调流水去重键（同一笔通知重复投递幂等）。
    """

    callback_id: str = Field(min_length=1, max_length=64, description="回调流水 ID（去重键）")
    payment_no: str = Field(min_length=1, max_length=64, description="支付单号")
    trade_no: str = Field(min_length=1, max_length=64, description="第三方渠道流水号")
    amount: Decimal = Field(gt=0, description="支付金额")
    result: Literal[*CALLBACK_RESULTS]  # type: ignore[valid-type]  # noqa: E501
    timestamp: int = Field(description="回调时间戳（秒）")
    sign: str = Field(min_length=1, max_length=255, description="回调签名（HMAC-SHA256）")


# ---------------- 响应 ----------------
class PaymentOut(BaseModel):
    """支付单响应（创建 / 查询）。"""

    model_config = ConfigDict(from_attributes=True)

    payment_no: str
    order_no: str
    method: str
    amount: Decimal
    status: str
    paid_at: datetime | None
    created_at: datetime

    @field_serializer("amount")
    def _ser_amount(self, v: Decimal) -> str:
        return str(v)


class PaymentRefundOut(BaseModel):
    """退款执行结果（重复退款幂等返回同一结果：同一售后单只退一次款）。"""

    payment_no: str
    order_no: str
    after_sale_no: str
    amount: Decimal
    status: str
    refunded_at: datetime | None

    @field_serializer("amount")
    def _ser_amount(self, v: Decimal) -> str:
        return str(v)


class PaymentCallbackOut(BaseModel):
    """回调处理响应：已处理返回当前支付状态（幂等：重复回调返回相同结果）。"""

    payment_no: str
    order_no: str
    status: str
    processed: bool = True  # 本次回调是否首次处理（false=重复回调，直接返回已处理结果）
    paid_at: datetime | None

"""Repository 层：支付单 / 回调流水 / 退款单 数据访问（只操作 payment_db）。

幂等设计（需求 5.4 / F09）：
- payments.payment_no 唯一：回调幂等键（同一支付单只处理一次业务变更）
- payment_callbacks.callback_id 唯一：回调去重（同一笔通知重复投递只入库一次）
- payments.order_no 可重复：订单可多次发起支付（失败重试），组合索引 (order_no, created_at)
- payment_refunds.after_sale_no 唯一：退款幂等键（同一售后单只退一次款）
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.payment import Payment, PaymentCallback, PaymentRefund


class PaymentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, payment: Payment) -> Payment:
        self.session.add(payment)
        return payment

    def get_by_payment_no(self, payment_no: str) -> Payment | None:
        return self.session.scalar(
            select(Payment).where(Payment.payment_no == payment_no)
        )

    def get_by_order_no(self, order_no: str) -> list[Payment]:
        return list(
            self.session.scalars(
                select(Payment)
                .where(Payment.order_no == order_no)
                .order_by(Payment.id)
            ).all()
        )


class PaymentRefundRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, refund: PaymentRefund) -> PaymentRefund:
        self.session.add(refund)
        return refund

    def get_by_after_sale_no(self, after_sale_no: str) -> PaymentRefund | None:
        """退款幂等预查：同一售后单已退款成功 → 直接返回首笔结果。"""
        return self.session.scalar(
            select(PaymentRefund).where(PaymentRefund.after_sale_no == after_sale_no)
        )


class PaymentCallbackRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, callback: PaymentCallback) -> PaymentCallback:
        self.session.add(callback)
        return callback

    def get_by_callback_id(self, callback_id: str) -> PaymentCallback | None:
        """回调去重预查：同一 callback_id 已处理过 → 直接返回该次处理结果。"""
        return self.session.scalar(
            select(PaymentCallback).where(PaymentCallback.callback_id == callback_id)
        )

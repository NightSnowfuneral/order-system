"""Application Service：支付用例编排（需求 5.4 模拟支付）。

创建支付（BUYER）：
1. 校验请求 → 2. 调 order-service 验证订单（存在 / PENDING_PAYMENT / 本人 / 金额一致）
→ 3. 创建支付单（PENDING）→ 返回支付单号

回调（SYSTEM，幂等核心）：
1. 验证签名（HMAC-SHA256 + 时间窗）→ 2. 验证 payment_no（存在）
→ 3. 验证订单（回调成功时订单仍可支付，否则记失败）→ 4. 判断是否已处理
→ 5. 已成功直接返回成功（不重复更新/不重复发事件）→ 6. 未处理才更新支付状态
→ 7. 发送 PaymentSucceeded 事件（Outbox，同事务）→ 8. order-service 消费后
   PENDING_PAYMENT → PENDING_SHIPMENT（消费幂等，见 order 侧）

幂等三重保证：
- payment_no 唯一：支付单状态终态化，重复回调不改状态不发事件
- callback_id 唯一：同一笔通知重复投递去重（预查 + UK 兜底）
- 事件消费幂等：order 侧状态机幂等（PENDING_SHIPMENT 再收事件直接返回）
"""
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.constants import (
    CALLBACK_RESULTS,
    FAILED,
    PENDING,
    REFUNDED,
    RESULT_SUCCESS,
    SUCCESS,
    build_callback_payload,
    new_payment_no,
)
from app.domain.payment_state_machine import PaymentStateMachine, PaymentStateMachineError
from app.domain.signature import verify_signature, verify_timestamp
from app.infrastructure.repositories import (
    PaymentCallbackRepository,
    PaymentRefundRepository,
    PaymentRepository,
)
from app.infrastructure.service_client import DownstreamError, ServiceClient
from app.models.payment import Payment, PaymentCallback, PaymentRefund
from app.schemas.payment import (
    PaymentCallbackOut,
    PaymentCallbackRequest,
    PaymentCreateRequest,
    PaymentOut,
    PaymentRefundOut,
    PaymentRefundRequest,
)
from shared import errors
from shared.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from shared.logging_config import logger
from shared.outbox import OutboxEventWriter
from shared.security import BuyerDataScope

# 订单状态（逻辑引用 order 域；跨服务不共享代码，独立声明）
ORDER_PENDING_PAYMENT = "PENDING_PAYMENT"


class PaymentService:
    """支付应用服务（session 由 get_db 注入；client 由 get_service_client 注入）。"""

    def __init__(self, session: Session, client: ServiceClient,
                 callback_sign_secret: str) -> None:
        self.session = session
        self.client = client  # order-service 下游客户端（测试可替换）
        self.callback_sign_secret = callback_sign_secret
        self.payments = PaymentRepository(session)
        self.callbacks = PaymentCallbackRepository(session)
        self.refunds = PaymentRefundRepository(session)

    # ================= 发起支付（BUYER） =================
    def create(self, user: dict, data: PaymentCreateRequest) -> PaymentOut:
        """创建支付单：验证订单（存在/可支付/本人/金额）→ PENDING。"""
        scope = BuyerDataScope(user)

        # 1) 调 order-service 验证订单
        order = self._get_order_or_raise(data.order_no)
        if order["status"] != ORDER_PENDING_PAYMENT:
            raise ConflictError("订单当前不可支付", code=errors.CONFLICT)
        if int(order["user_id"]) != scope.user_id:
            raise ForbiddenError("只能支付自己的订单", code=errors.FORBIDDEN)
        if Decimal(order["total_amount"]) != data.amount:
            raise BadRequestError(
                f"支付金额与订单总额不一致: {order['total_amount']}", code=errors.BAD_REQUEST,
            )

        # 2) 创建支付单（PENDING）
        payment = Payment(
            payment_no=new_payment_no(),
            order_no=data.order_no,
            user_id=scope.user_id,
            method=data.method,
            amount=data.amount,
            status=PENDING,
            refunded_amount=Decimal("0.00"),
        )
        self.payments.create(payment)
        self.session.commit()
        return PaymentOut.model_validate(payment)

    # ================= 支付回调（SYSTEM，幂等核心） =================
    def callback(self, user: dict, data: PaymentCallbackRequest) -> PaymentCallbackOut:
        """处理模拟第三方回调：验签 → 验证支付单/订单 → 幂等 → 更新状态 + 事件。"""
        # 1) 验证签名（HMAC + 时间窗防重放）
        canonical = build_callback_payload(
            data.payment_no, data.trade_no, str(data.amount), data.result, data.timestamp,
        )
        if not verify_signature(self.callback_sign_secret, canonical, data.sign):
            raise BadRequestError("回调签名校验失败", code=errors.VALIDATION_ERROR)
        if not verify_timestamp(data.timestamp):
            raise BadRequestError("回调时间戳超出时间窗", code=errors.VALIDATION_ERROR)

        # 2) 回调去重：同一 callback_id 已处理 → 直接返回该次结果（不重复处理）
        existing_cb = self.callbacks.get_by_callback_id(data.callback_id)
        if existing_cb is not None:
            payment = self._get_payment_or_404(data.payment_no)
            return PaymentCallbackOut(
                payment_no=payment.payment_no, order_no=payment.order_no,
                status=payment.status, processed=False, paid_at=payment.paid_at,
            )

        # 3) 验证 payment_no
        payment = self._get_payment_or_404(data.payment_no)

        # 4) 判断是否已处理：已成功 → 直接返回成功（不更新状态、不发事件）
        if payment.status == SUCCESS:
            return PaymentCallbackOut(
                payment_no=payment.payment_no, order_no=payment.order_no,
                status=payment.status, processed=False, paid_at=payment.paid_at,
            )
        if payment.status == FAILED:
            # 终态：失败后不再接受回调（幂等返回当前状态）
            return PaymentCallbackOut(
                payment_no=payment.payment_no, order_no=payment.order_no,
                status=payment.status, processed=False, paid_at=payment.paid_at,
            )

        # 5) 验证订单：成功回调时订单必须仍可支付（防已取消/已支付订单被成功回调）
        target = SUCCESS if data.result == RESULT_SUCCESS else FAILED
        if data.result == RESULT_SUCCESS:
            if Decimal(str(data.amount)) != payment.amount:
                raise BadRequestError("回调金额与支付单不一致", code=errors.VALIDATION_ERROR)
            try:
                order = self.client.get_order(payment.order_no)
            except DownstreamError as exc:
                self._raise_downstream(exc)
            if order["status"] != ORDER_PENDING_PAYMENT:
                # 订单已取消/已支付：成功回调无效 → 记失败（不发成功事件）
                target = FAILED
                logger.warning("回调时订单状态异常 %s，支付 %s 记失败",
                               order["status"], payment.payment_no)

        # 6) 未处理才更新支付状态（状态机终态不可变 + 幂等）
        try:
            PaymentStateMachine(payment).transition(target)
        except PaymentStateMachineError:
            raise ConflictError("支付状态冲突", code=errors.CONFLICT)

        # 7) 记录回调流水 + 成功事件（Outbox，同事务）
        callback_row = PaymentCallback(
            payment_no=payment.payment_no,
            callback_id=data.callback_id,
            signature=data.sign,
            raw_body=data.model_dump_json(),
            process_status="SUCCESS" if target == SUCCESS else "FAILED",
        )
        self.callbacks.create(callback_row)
        if target == SUCCESS:
            OutboxEventWriter.add(
                self.session,
                event_type="PaymentSucceeded",
                aggregate_type="payment",
                aggregate_id=payment.payment_no,
                payload={
                    "payment_no": payment.payment_no,
                    "order_no": payment.order_no,
                    "amount": str(payment.amount),
                    "method": payment.method,
                    "trade_no": data.trade_no,
                    "paid_at": payment.paid_at.isoformat() if payment.paid_at else None,
                },
            )
        try:
            self.session.commit()
        except IntegrityError:
            # 并发重复回调（同 callback_id 竞争 UK）：回滚后按已处理返回
            self.session.rollback()
            logger.warning("回调并发去重（callback_id=%s）", data.callback_id)
            payment = self._get_payment_or_404(data.payment_no)
            return PaymentCallbackOut(
                payment_no=payment.payment_no, order_no=payment.order_no,
                status=payment.status, processed=False, paid_at=payment.paid_at,
            )

        return PaymentCallbackOut(
            payment_no=payment.payment_no, order_no=payment.order_no,
            status=payment.status, processed=True, paid_at=payment.paid_at,
        )

    # ================= 售后退款（SYSTEM，F09，幂等核心） =================
    def refund(self, user: dict, data: PaymentRefundRequest) -> PaymentRefundOut:
        """执行退款（仅全额）：after_sale_no 唯一 = 退款幂等键。

        流程：幂等预查 → 校验支付单（存在/已支付）→ 超额退款守卫
        → SUCCESS → REFUNDED（状态机）→ 写退款单（UK 兜底并发同键）
        → IntegrityError 回滚 → 幂等返回首笔结果。

        部分退款禁止（需求 5.5）：amount 必须 ≤ 可退余额，且每次退款后
        payments.refunded_amount 累加（防超额）；本系统全额退一次即达 REFUNDED。
        """
        # 1) 幂等判重：同一售后单已退款成功 → 返回首笔结果（不重复扣钱）
        existing = self.refunds.get_by_after_sale_no(data.after_sale_no)
        if existing is not None:
            return self._refund_out(existing)

        # 2) 解析支付单：显式 payment_no 或按订单取唯一的 SUCCESS 支付单
        payment = self._resolve_payment(data)
        if payment.status != SUCCESS:
            raise ConflictError(
                f"支付单状态 {payment.status} 不可退款（须 SUCCESS）", code=errors.CONFLICT,
            )

        # 3) 超额退款守卫：amount ≤ amount − refunded_amount（部分退款也在此收窄为全额）
        refundable = payment.amount - payment.refunded_amount
        if data.amount > refundable:
            raise ConflictError(
                f"退款金额超出可退余额: {data.amount} > {refundable}", code=errors.CONFLICT,
            )

        # 4) 状态机迁移 SUCCESS → REFUNDED（终态，重复调用幂等返回）
        try:
            PaymentStateMachine(payment).transition(REFUNDED)
        except PaymentStateMachineError:
            raise ConflictError("支付状态冲突，无法退款", code=errors.CONFLICT)

        # 5) 同事务写退款单（after_sale_no UK 兜底并发同键）
        payment.refunded_amount += data.amount
        refund = PaymentRefund(
            payment_no=payment.payment_no,
            order_no=payment.order_no,
            after_sale_no=data.after_sale_no,
            amount=data.amount,
            status="SUCCESS",
            refunded_at=payment.refunded_at,
        )
        self.refunds.create(refund)
        try:
            self.session.commit()
        except IntegrityError:
            # 并发重复退款（同 after_sale_no 竞争 UK）：回滚后按首笔已处理返回
            self.session.rollback()
            logger.warning("退款并发去重（after_sale_no=%s）", data.after_sale_no)
            existing = self.refunds.get_by_after_sale_no(data.after_sale_no)
            if existing is None:  # 对方事务也失败回滚（理论不可达），如实抛错
                raise ConflictError("退款冲突，请重试", code=errors.CONFLICT)
            return self._refund_out(existing)
        logger.info("退款成功 payment_no=%s after_sale_no=%s amount=%s",
                    payment.payment_no, data.after_sale_no, data.amount)
        return self._refund_out(refund)

    # ================= 查询支付（BUYER self） =================
    def get(self, user: dict, payment_no: str) -> PaymentOut:
        """查询自己的支付单（数据隔离：他人支付单 403）。"""
        scope = BuyerDataScope(user)
        payment = self._get_payment_or_404(payment_no)
        if payment.user_id != scope.user_id:
            raise ForbiddenError("只能查询自己的支付单", code=errors.FORBIDDEN)
        return PaymentOut.model_validate(payment)

    # ================= 内部辅助 =================
    def _get_order_or_raise(self, order_no: str) -> dict:
        try:
            return self.client.get_order(order_no)
        except DownstreamError as exc:
            self._raise_downstream(exc)

    def _get_payment_or_404(self, payment_no: str) -> Payment:
        payment = self.payments.get_by_payment_no(payment_no)
        if payment is None:
            raise NotFoundError(f"支付单不存在: {payment_no}", code=errors.NOT_FOUND)
        return payment

    def _resolve_payment(self, data: PaymentRefundRequest) -> Payment:
        """解析退款目标支付单：显式 payment_no 或按订单取唯一的 SUCCESS 支付单。"""
        if data.payment_no:
            return self._get_payment_or_404(data.payment_no)
        payments = [p for p in self.payments.get_by_order_no(data.order_no) if p.status == SUCCESS]
        if not payments:
            raise ConflictError(
                f"订单 {data.order_no} 无已支付成功的支付单，无法退款", code=errors.CONFLICT,
            )
        return payments[-1]  # 最新的 SUCCESS 支付单（退款完成后订单关闭，不会新增）

    @staticmethod
    def _refund_out(refund: PaymentRefund) -> PaymentRefundOut:
        """构造退款结果（幂等回查复用：同一售后单返回同一结果）。"""
        return PaymentRefundOut(
            payment_no=refund.payment_no,
            order_no=refund.order_no,
            after_sale_no=refund.after_sale_no,
            amount=refund.amount,
            status=refund.status,
            refunded_at=refund.refunded_at,
        )

    def _raise_downstream(self, exc: DownstreamError) -> Any:
        if exc.status_code == 404:
            raise NotFoundError("订单不存在", code=errors.NOT_FOUND) from exc
        raise ServiceUnavailableError(
            f"order-service 调用失败: {exc.message}",
            code=errors.DOWNSTREAM_ERROR if exc.status_code >= 500 else exc.code or errors.DEPENDENCY_UNAVAILABLE,
        ) from exc

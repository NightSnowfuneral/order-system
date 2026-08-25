"""Application Service：售后用例编排（需求 5.5 F09）。

核心流程：
- 仅退款：买家申请 → 商家审核通过 → 订单 REFUNDING（同步）→ 退款（同步，幂等）
  → COMPLETED + 双事件（订单关闭 / 库存释放锁定）
- 退货退款：买家申请 → 商家审核通过 → 买家填物流 → 商家确认收货 → 订单 REFUNDING（同步）
  → 退款（同步，幂等）→ COMPLETED + 双事件（订单关闭 / 已售回补）
- 驳回：REVIEW_REJECTED 终态，可重新申请

幂等保证（用户要求三处）：
- 退款幂等：payment_refunds.after_sale_no 唯一（预查 + UK 兜底），重复执行返回首笔结果
- 库存回补幂等：inventory_log.biz_key = after_sale_no+sku_id+refund 唯一（释放走
  order_no+sku_id+release，复用取消链路），重复事件不重复回补
- 重复审核：状态机守卫（仅 PENDING_REVIEW 可审核）+ uk_aftersale_active 兜底 +
  已批准状态重复审核幂等返回/继续推进

失败可重试（最终一致）：退款执行中（REFUNDING / 仅退款已批准未推进）由调度器
（或手动触发）重试 _execute_refund，各步骤均幂等。
"""
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.after_sale_state_machine import AfterSaleStateMachine, AfterSaleStateMachineError
from app.domain.constants import (
    COMPLETED,
    OPERATOR_MERCHANT,
    OPERATOR_SYSTEM,
    OPERATOR_USER,
    PENDING_REVIEW,
    REFUNDING,
    REFUND_ONLY,
    REFUND_ONLY_ORDER_STATUSES,
    REVIEW_PASSED,
    REVIEW_REJECTED,
    RETURN_REFUND,
    RETURN_REFUND_ORDER_STATUSES,
    RETURN_SHIPPED,
    new_after_sale_no,
)
from app.infrastructure.repositories import (
    AfterSaleItemRepository,
    AfterSaleLogRepository,
    AfterSaleRepository,
)
from app.infrastructure.service_client import DownstreamError, ServiceClient
from app.models.after_sale import AfterSale, AfterSaleItem, AfterSaleLog
from app.schemas.after_sale import (
    AfterSaleCreateRequest,
    AfterSaleDetailOut,
    AfterSaleItemOut,
    AfterSaleLogOut,
    AfterSaleOut,
    AfterSalePageOut,
    ReturnShipRequest,
    ReviewRequest,
)
from shared import errors
from shared.db import utcnow
from shared.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from shared.logging_config import logger
from shared.outbox import OutboxEventWriter
from shared.security import ROLE_BUYER, ROLE_MERCHANT, BuyerDataScope, MerchantDataScope

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100

# 退款重试扫描的合法状态：退款执行中 + 仅退款已批准未推进（审核通过后下游失败）
_RETRY_STATUSES = (
    "REFUNDING",
    "REVIEW_PASSED",
    "RETURN_SHIPPED",
    "COMPLETED",  # 哨兵：占位防 SQL in () 语法问题（实际过滤在应用层按类型）
)


class AfterSaleService:
    """售后应用服务（session 由 get_db 注入；client 由 get_service_client 注入）。"""

    def __init__(self, session: Session, client: ServiceClient) -> None:
        self.session = session
        self.client = client  # order/payment 下游客户端（测试可替换）
        self.after_sales = AfterSaleRepository(session)
        self.items_repo = AfterSaleItemRepository(session)
        self.logs = AfterSaleLogRepository(session)

    # ================= 售后申请（BUYER） =================
    def create(self, user: dict, data: AfterSaleCreateRequest) -> AfterSaleDetailOut:
        """申请售后：校验订单归属/状态/明细 → 计算退款金额 → 建单（PENDING_REVIEW）。"""
        scope = BuyerDataScope(user)
        order = self._get_order_or_raise(data.order_no)

        # 数据隔离：只能给自己的订单申请售后
        if int(order["user_id"]) != scope.user_id:
            raise ForbiddenError("只能为自己的订单申请售后", code=errors.FORBIDDEN)

        # 订单状态校验：仅退款=已支付未发货；退货退款=已发货/已完成
        if data.type == REFUND_ONLY and order["status"] not in REFUND_ONLY_ORDER_STATUSES:
            raise ConflictError(
                f"仅退款仅限已支付未发货订单（当前 {order['status']}）", code=errors.CONFLICT,
            )
        if data.type == RETURN_REFUND and order["status"] not in RETURN_REFUND_ORDER_STATUSES:
            raise ConflictError(
                f"退货退款仅限已发货/已完成订单（当前 {order['status']}）", code=errors.CONFLICT,
            )

        # 应用层「每订单最多一条进行中售后」（uk_aftersale_active 兜底并发同键）
        if self.after_sales.get_active_by_order_and_type(data.order_no, data.type) is not None:
            raise ConflictError(
                f"该订单已有进行中的{data.type}售后，请勿重复申请", code=errors.CONFLICT,
            )

        # 明细校验与退款金额计算（部分退款禁止：仅退款=订单总额；退货退款=退货明细合计）
        order_items = {it["order_item_no"]: it for it in order.get("items") or []}

        after_sale = AfterSale(
            after_sale_no=new_after_sale_no(),
            order_no=data.order_no,
            user_id=scope.user_id,
            merchant_id=int(order["merchant_id"]),
            type=data.type,
            reason=data.reason,
            refund_amount=Decimal("0.00"),  # 明细计算后回填（见下）
            status=PENDING_REVIEW,
        )
        self.after_sales.create(after_sale)
        self.session.flush()  # 先落库取 after_sale.id，供明细外键

        if data.type == REFUND_ONLY:
            if not order_items:
                raise BadRequestError("订单无明细，无法退款", code=errors.BAD_REQUEST)
            refund_amount = Decimal(order["total_amount"])
            rows = [
                AfterSaleItem(
                    after_sale_id=after_sale.id,
                    order_item_no=it["order_item_no"], sku_id=int(it["sku_id"]),
                    quantity=int(it["quantity"]),
                    unit_price=Decimal(it["unit_price"]),
                    refund_amount=Decimal(it["total_price"]),
                )
                for it in order_items.values()
            ]
        else:
            if not data.items:
                raise BadRequestError("退货退款必须填写退货明细", code=errors.BAD_REQUEST)
            rows = []
            refund_amount = Decimal("0.00")
            seen: set[str] = set()
            for req in data.items:
                if req.order_item_no in seen:
                    raise BadRequestError(
                        f"明细重复: {req.order_item_no}", code=errors.BAD_REQUEST,
                    )
                seen.add(req.order_item_no)
                item = order_items.get(req.order_item_no)
                if item is None:
                    raise BadRequestError(
                        f"明细不属于该订单: {req.order_item_no}", code=errors.BAD_REQUEST,
                    )
                if req.quantity > int(item["quantity"]):
                    raise BadRequestError(
                        f"退货数量超过购买数量: {req.order_item_no}", code=errors.BAD_REQUEST,
                    )
                rows.append(AfterSaleItem(
                    after_sale_id=after_sale.id,
                    order_item_no=req.order_item_no, sku_id=int(item["sku_id"]),
                    quantity=req.quantity, unit_price=Decimal(item["unit_price"]),
                    refund_amount=Decimal(item["unit_price"]) * req.quantity,
                ))
                refund_amount += Decimal(item["unit_price"]) * req.quantity

        after_sale.refund_amount = refund_amount  # 回填最终退款金额
        self.items_repo.add_all(rows)
        self._log(after_sale, None, PENDING_REVIEW, OPERATOR_USER, "买家申请售后")
        try:
            self.session.commit()
        except IntegrityError:
            # 并发同键（同单同类型同状态同时申请）：回滚后如实报冲突
            self.session.rollback()
            raise ConflictError(
                f"该订单已有进行中的{data.type}售后，请勿重复申请", code=errors.CONFLICT,
            ) from None
        logger.info("售后申请成功 after_sale_no=%s type=%s", after_sale.after_sale_no, data.type)
        return self._detail(after_sale)

    # ================= 商家审核（MERCHANT） =================
    def review(self, user: dict, after_sale_no: str, data: ReviewRequest) -> AfterSaleDetailOut:
        """商家审核：同意（仅退款→立即进入退款执行）/ 驳回（终态，可重新申请）。"""
        scope = MerchantDataScope(user)
        after_sale = self._get_and_scope(after_sale_no, scope.merchant_id)

        if data.approve:
            # 幂等：已批准（含进行中/已完成）直接返回或继续推进，不重复审核处理
            if after_sale.status == REVIEW_REJECTED:
                raise ConflictError("该售后已被驳回，不可重复审核", code=errors.CONFLICT)
            if after_sale.status == PENDING_REVIEW:
                self._transition(after_sale, REVIEW_PASSED, OPERATOR_MERCHANT, "商家审核通过",
                                 operator=str(scope.merchant_id))
                self.session.commit()
            if after_sale.type == REFUND_ONLY:
                # 仅退款：审核通过即推进退款执行（幂等；下游失败留在 REVIEW_PASSED 由调度器重试）
                self._execute_refund(after_sale)
            return self._detail(after_sale)
        # 驳回
        if after_sale.status == REVIEW_REJECTED:
            return self._detail(after_sale)  # 幂等：重复驳回返回当前状态
        if after_sale.status != PENDING_REVIEW:
            raise ConflictError(
                f"当前状态 {after_sale.status} 不可驳回（仅待审核可驳回）", code=errors.CONFLICT,
            )
        if not data.reason:
            raise BadRequestError("驳回必须填写原因", code=errors.BAD_REQUEST)
        after_sale.rejected_reason = data.reason
        self._transition(after_sale, REVIEW_REJECTED, OPERATOR_MERCHANT,
                         f"商家驳回：{data.reason}", operator=str(scope.merchant_id))
        self.session.commit()
        return self._detail(after_sale)

    # ================= 填写退货物流（BUYER） =================
    def return_ship(self, user: dict, after_sale_no: str, data: ReturnShipRequest) -> AfterSaleDetailOut:
        """买家填写退货物流（退货退款，审核通过后）：REVIEW_PASSED → RETURN_SHIPPED。"""
        scope = BuyerDataScope(user)
        after_sale = self._get_and_scope(after_sale_no, scope.user_id)

        if after_sale.type != RETURN_REFUND:
            raise ConflictError("仅退款售后无需填写退货物流", code=errors.CONFLICT)
        if after_sale.status == RETURN_SHIPPED:
            return self._detail(after_sale)  # 幂等：重复填写返回当前状态
        if after_sale.status != REVIEW_PASSED:
            raise ConflictError(
                f"当前状态 {after_sale.status} 不可填写退货物流（须审核通过）",
                code=errors.CONFLICT,
            )
        after_sale.return_company = data.company
        after_sale.return_tracking_no = data.tracking_no
        after_sale.return_shipped_at = utcnow()
        self._transition(after_sale, RETURN_SHIPPED, OPERATOR_USER,
                         f"买家填写退货物流：{data.company} {data.tracking_no}")
        self.session.commit()
        return self._detail(after_sale)

    # ================= 商家确认收货（MERCHANT） =================
    def receive(self, user: dict, after_sale_no: str) -> AfterSaleDetailOut:
        """商家确认收到退货（退货退款）：RETURN_SHIPPED → 退款执行 → COMPLETED。"""
        scope = MerchantDataScope(user)
        after_sale = self._get_and_scope(after_sale_no, scope.merchant_id)

        if after_sale.type != RETURN_REFUND:
            raise ConflictError("仅退款售后无需确认收货", code=errors.CONFLICT)
        if after_sale.status == COMPLETED:
            return self._detail(after_sale)  # 幂等
        if after_sale.status == REFUNDING:
            self._execute_refund(after_sale)  # 幂等推进（退款重试）
            return self._detail(after_sale)
        if after_sale.status != RETURN_SHIPPED:
            raise ConflictError(
                f"当前状态 {after_sale.status} 不可确认收货（须买家已发货）",
                code=errors.CONFLICT,
            )
        self._execute_refund(after_sale)
        return self._detail(after_sale)

    # ================= 售后查询（BUYER self / MERCHANT self） =================
    def query(
        self,
        user: dict,
        *,
        status: str | None = None,
        order_no: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> AfterSalePageOut:
        """售后列表：BUYER 只见自己的（user_id）；MERCHANT 只见本商户的（merchant_id）。"""
        page, page_size = self._pagination(page, page_size)
        roles = set(user.get("roles") or [])
        if ROLE_BUYER in roles:
            scope = BuyerDataScope(user)
            rows, total = self.after_sales.page(
                page=page, page_size=page_size, user_id=scope.user_id,
                status=status, order_no=order_no,
            )
        elif ROLE_MERCHANT in roles:
            scope = MerchantDataScope(user)
            rows, total = self.after_sales.page(
                page=page, page_size=page_size, merchant_id=scope.merchant_id,
                status=status, order_no=order_no,
            )
        else:
            raise ForbiddenError("无权查看售后记录", code=errors.FORBIDDEN)
        return AfterSalePageOut(
            items=[AfterSaleOut.model_validate(r) for r in rows],
            total=total, page=page, page_size=page_size,
        )

    def detail(self, user: dict, after_sale_no: str) -> AfterSaleDetailOut:
        """售后详情：BUYER 只能看自己的；MERCHANT 只能看本商户的。"""
        roles = set(user.get("roles") or [])
        if ROLE_BUYER in roles:
            scope = BuyerDataScope(user)
            after_sale = self._get_and_scope(after_sale_no, scope.user_id)
        elif ROLE_MERCHANT in roles:
            scope = MerchantDataScope(user)
            after_sale = self._get_and_scope(after_sale_no, scope.merchant_id)
        else:
            raise ForbiddenError("无权查看售后记录", code=errors.FORBIDDEN)
        return self._detail(after_sale)

    # ================= 退款重试（SYSTEM 调度器 / 手动触发） =================
    def retry_refunds(self, user: dict, *, delay_seconds: float, limit: int = 50) -> int:
        """扫描超时未推进的退款（REFUNDING + 仅退款已批准未推进）重试，幂等。

        delay_seconds <= 0 表示不按时间过滤（手动触发立即重试全部卡住单）；
        调度器传入正延迟（默认 300s），只重试超时未推进的单。
        """
        # 退款执行中一律重试；仅退款 REVIEW_PASSED（审核通过后下游失败）也重试
        from datetime import timedelta

        before = None
        if delay_seconds > 0:
            before = utcnow() - timedelta(seconds=delay_seconds)
        rows = self.after_sales.list_for_refund_retry(
            ("REFUNDING", "REVIEW_PASSED", "RETURN_SHIPPED", "COMPLETED"),
            before, limit,
        )
        processed = 0
        for after_sale in rows:
            if after_sale.status == COMPLETED:
                continue
            if after_sale.status == RETURN_SHIPPED:
                continue  # 等买家填物流/商家收货的退货退款不自动推进
            if after_sale.status == REVIEW_PASSED and after_sale.type != REFUND_ONLY:
                continue  # 退货退款等买家填物流，不自动推进
            try:
                self._execute_refund(after_sale)
                processed += 1
            except Exception as exc:  # noqa: BLE001 —— 单条失败不阻塞整批重试
                logger.warning("退款重试失败 after_sale_no=%s: %s",
                               after_sale.after_sale_no, exc)
        return processed

    # ================= 退款执行（幂等核心） =================
    def _execute_refund(self, after_sale: AfterSale) -> None:
        """推进退款执行直至 COMPLETED（各步骤幂等，可安全重试）。

        步骤：状态守卫 → 订单迁移 REFUNDING（同步，幂等）→ 执行退款（同步，幂等）
        → COMPLETED + 双 outbox 事件（订单关闭 / 库存回补）同事务提交。
        """
        if after_sale.status == COMPLETED:
            return  # 幂等：已完成的售后不再处理

        # 状态守卫（非法状态流转保护）：仅允许推进合法状态
        if after_sale.status == REVIEW_PASSED and after_sale.type != REFUND_ONLY:
            raise ConflictError("退货退款等待买家填写物流，不可推进退款", code=errors.CONFLICT)
        if after_sale.status == RETURN_SHIPPED and after_sale.type != RETURN_REFUND:
            raise ConflictError("非法状态：仅退款不应处于退货待收货", code=errors.CONFLICT)
        if after_sale.status not in (REVIEW_PASSED, RETURN_SHIPPED, REFUNDING):
            raise ConflictError(
                f"当前状态 {after_sale.status} 不可执行退款", code=errors.CONFLICT,
            )

        # 1) 订单迁移 REFUNDING（审核通过/确认收货时同步调用，幂等）
        if after_sale.status != REFUNDING:
            try:
                self.client.enter_refunding(after_sale.order_no, after_sale.after_sale_no,
                                            after_sale.type)
            except DownstreamError as exc:
                self._raise_downstream(exc, "订单状态迁移失败")
            self._transition(after_sale, REFUNDING, OPERATOR_SYSTEM, "订单进入退款中")
            self.session.commit()

        # 2) 执行退款（payment 内部端点，after_sale_no 幂等：重复执行返回首笔结果）
        try:
            refund = self.client.refund_payment(
                after_sale.order_no, after_sale.after_sale_no, after_sale.refund_amount,
            )
        except DownstreamError as exc:
            self._raise_downstream(exc, "退款执行失败")
        after_sale.refund_payment_no = refund.get("payment_no")

        # 3) COMPLETED + 双事件（同事务）
        self._transition(after_sale, COMPLETED, OPERATOR_SYSTEM,
                         f"退款成功（payment_no={refund.get('payment_no')}）")
        after_sale.completed_at = utcnow()
        items = self._inventory_items(after_sale)
        OutboxEventWriter.add(
            self.session, event_type="RefundCompleted",
            aggregate_type="after_sale", aggregate_id=after_sale.after_sale_no,
            payload={
                "after_sale_no": after_sale.after_sale_no,
                "order_no": after_sale.order_no,
                "type": after_sale.type,
                "refund_amount": str(after_sale.refund_amount),
                "refund_payment_no": refund.get("payment_no"),
                "completed_at": after_sale.completed_at.isoformat(),
            },
        )
        OutboxEventWriter.add(
            self.session, event_type="after_sale.inventory_refund",
            aggregate_type="after_sale", aggregate_id=after_sale.after_sale_no,
            payload={
                "after_sale_no": after_sale.after_sale_no,
                "order_no": after_sale.order_no,
                "type": after_sale.type,
                "items": items,
            },
        )
        self.session.commit()
        logger.info("售后退款完成 after_sale_no=%s type=%s amount=%s",
                    after_sale.after_sale_no, after_sale.type, after_sale.refund_amount)

    # ================= 内部辅助 =================
    def _inventory_items(self, after_sale: AfterSale) -> list[dict]:
        """库存回补明细（按 sku 聚合数量）：
        仅退款=整单锁定释放（release）；退货退款=退货明细已售回补（refund）。"""
        rows = self.items_repo.list_by_after_sale(after_sale.id)
        aggregated: dict[int, int] = {}
        for row in rows:
            aggregated[row.sku_id] = aggregated.get(row.sku_id, 0) + row.quantity
        return [{"sku_id": sku_id, "quantity": qty}
                for sku_id, qty in sorted(aggregated.items())]

    def _get_and_scope(self, after_sale_no: str, owner_id: int) -> AfterSale:
        """取售后单并做数据隔离校验（owner_id：买家 user_id 或商家 merchant_id）。"""
        after_sale = self.after_sales.get_by_after_sale_no(after_sale_no)
        if after_sale is None:
            raise NotFoundError(f"售后单不存在: {after_sale_no}", code=errors.NOT_FOUND)
        if after_sale.user_id != owner_id and after_sale.merchant_id != owner_id:
            raise ForbiddenError("无权操作该售后单", code=errors.FORBIDDEN)
        return after_sale

    def _get_order_or_raise(self, order_no: str) -> dict:
        try:
            return self.client.get_order(order_no)
        except DownstreamError as exc:
            self._raise_downstream(exc, "订单查询失败")

    def _raise_downstream(self, exc: DownstreamError, action: str) -> Any:
        if exc.status_code == 404:
            raise NotFoundError("订单不存在", code=errors.NOT_FOUND) from exc
        if exc.status_code == 409:
            raise ConflictError(f"{action}：{exc.message}", code=errors.CONFLICT) from exc
        raise ServiceUnavailableError(
            f"{action}：下游服务不可用", code=errors.DOWNSTREAM_ERROR,
        ) from exc

    def _transition(self, after_sale: AfterSale, to_status: str, operator_type: str,
                    remark: str, operator: str | None = None) -> None:
        """状态机迁移 + 状态日志（同一事务，失败回滚）。"""
        try:
            AfterSaleStateMachine(after_sale).transition(to_status)
        except AfterSaleStateMachineError:
            raise ConflictError(
                f"非法售后状态流转: {after_sale.status} → {to_status}", code=errors.CONFLICT,
            ) from None
        self._log(after_sale, after_sale.status, to_status, operator_type, remark, operator)

    def _log(self, after_sale: AfterSale, from_status: str | None, to_status: str,
             operator_type: str, remark: str, operator: str | None = None) -> None:
        if operator is None:
            # 买家操作默认记买家 user id；商家操作由调用方显式传 merchant id
            operator = str(after_sale.user_id)
        self.logs.create(AfterSaleLog(
            after_sale_id=after_sale.id, from_status=from_status, to_status=to_status,
            operator=operator, operator_type=operator_type, remark=remark,
        ))

    def _detail(self, after_sale: AfterSale) -> AfterSaleDetailOut:
        """构造详情（含明细 + 状态日志）。"""
        from sqlalchemy import select

        from app.models.after_sale import AfterSaleLog
        items = [AfterSaleItemOut.model_validate(i)
                 for i in self.items_repo.list_by_after_sale(after_sale.id)]
        log_rows = self.session.scalars(
            select(AfterSaleLog).where(AfterSaleLog.after_sale_id == after_sale.id)
            .order_by(AfterSaleLog.id)
        ).all()
        logs = [AfterSaleLogOut.model_validate(l) for l in log_rows]
        base = AfterSaleOut.model_validate(after_sale)
        return AfterSaleDetailOut(**base.model_dump(), items=items, logs=logs)

    @staticmethod
    def _pagination(page: int, page_size: int) -> tuple[int, int]:
        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)
        return page, page_size

"""Application Service：订单用例编排（创建 / 取消 / 发货 / 确认 / 查询）。

创建订单流程（docs/order-flow.md + 需求 5.3）：
1. 校验请求（幂等键 client_request_id、SKU 不重复）
2. 调用 product-service 确认 SKU 存在且可购买，取名称/价格快照
3. 调用 inventory-service 库存预占（内部端点，幂等）
4. 创建订单 + 明细 + 初始状态日志 + OrderCreated Outbox（同一事务提交）
5. 失败补偿：任何失败必须释放已预占库存（幂等释放）

状态变更约束：全部经由 OrderStateMachine.transition()，禁止直接修改 order.status；
库存联动：→CANCELLED 同步释放库存（F04），→SHIPPED 写 OrderShipped Outbox（异步扣减）。

数据隔离：BUYER 只能操作自己的订单（BuyerDataScope），MERCHANT 只能操作本商户
订单（MerchantDataScope）；SYSTEM 经内部端点执行超时取消/自动确认。
"""
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.masking import mask_phone

from app.domain.constants import (
    CANCELLED,
    CLOSED,
    COMPLETED,
    OPERATOR_MERCHANT,
    OPERATOR_SYSTEM,
    OPERATOR_USER,
    PENDING_PAYMENT,
    PENDING_SHIPMENT,
    REFUNDING,
    SHIPPED,
    SKU_ON_SALE,
    assert_items_unique,
    new_order_no,
    order_expire_at,
)
from app.domain.order_state_machine import OrderStateMachine, OrderStateMachineError
from app.infrastructure.repositories import (
    OrderItemRepository,
    OrderRepository,
    OrderStatusLogRepository,
)
from app.infrastructure.service_client import DownstreamError, ServiceClient
from app.models.order import Order, OrderItem, OrderStatusLog
from app.schemas.order import (
    OrderActionOut,
    OrderCreateRequest,
    OrderDetailOut,
    OrderItemOut,
    OrderOut,
    OrderPageOut,
    OrderStatusLogOut,
    ShipRequest,
    ShipmentOut,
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


class OrderService:
    """订单应用服务（session 由 get_db 注入；client 由 get_service_client 注入）。"""

    def __init__(self, session: Session, client: ServiceClient) -> None:
        self.session = session
        self.client = client  # product / inventory 下游客户端（测试可替换）
        self.orders = OrderRepository(session)
        self.item_repo = OrderItemRepository(session)
        self.status_logs = OrderStatusLogRepository(session)
        self.machine = OrderStateMachine(session)

    # ================= 创建订单 =================
    def create(self, user: dict, data: OrderCreateRequest) -> OrderDetailOut:
        """创建订单（BUYER）。重复 client_request_id → 幂等返回原订单。"""
        scope = BuyerDataScope(user)  # 仅买家可创建订单
        assert_items_unique(data.items)

        # 幂等预查：同一 client_request_id 已下单 → 返回原订单（不重复预占/创建）
        existing = self.orders.get_by_client_request_id(data.client_request_id)
        if existing is not None:
            return self._detail(existing)

        # 1) 校验 SKU 存在且可购买（product-service），同时取商品快照
        snapshots: list[tuple[object, dict]] = []
        merchant_ids: set[int] = set()
        for item in data.items:
            sku = self._get_sku(item.sku_id)
            if sku.get("sku_status") != SKU_ON_SALE or sku.get("spu_status") != SKU_ON_SALE:
                raise ConflictError(
                    f"商品不可购买: {sku.get('sku_name')}", code=errors.CONFLICT,
                )
            snapshots.append((item, sku))
            merchant_ids.add(int(sku["merchant_id"]))
        if len(merchant_ids) > 1:
            raise BadRequestError(
                "订单内商品分属不同商家，无法合并下单", code=errors.BAD_REQUEST,
            )
        merchant_id = merchant_ids.pop()

        # 2) 库存预占（inventory-service，内部端点幂等）
        order_no = new_order_no()
        occupied: list[tuple[object, dict]] = []
        try:
            for item, sku in snapshots:
                try:
                    self.client.occupy(item.sku_id, order_no, item.quantity)
                except DownstreamError:
                    # 预占结果不确定（超时/断连时下游可能已提交）→ 同样纳入补偿，
                    # 由幂等 release 兜底：未预占则 404 无副作用，已预占则正确回补。
                    occupied.append((item, sku))
                    raise
                occupied.append((item, sku))
        except DownstreamError as exc:
            self._release_compensation(order_no, occupied)  # 失败 → 库存释放补偿
            self._raise_downstream(exc)

        # 3) 创建订单 + 明细 + 初始状态日志 + OrderCreated Outbox（同一事务）
        order = Order(
            order_no=order_no,
            client_request_id=data.client_request_id,
            user_id=scope.user_id,
            merchant_id=merchant_id,
            status=PENDING_PAYMENT,
            total_amount=Decimal("0"),
            freight_amount=Decimal("0"),
            receiver_name=data.receiver_name.strip(),
            receiver_phone=data.receiver_phone.strip(),
            receiver_address=data.receiver_address.strip(),
            expire_at=order_expire_at(),
        )
        try:
            self.orders.create(order)
            self.session.flush()  # 取得 order.id
            items = self._build_items(order, snapshots)
            self.session.add_all(items)
            self.session.add(OrderStatusLog(
                order_id=order.id, from_status=None, to_status=PENDING_PAYMENT,
                operator=str(scope.user_id), operator_type=OPERATOR_USER,
                remark="创建订单",
            ))
            OutboxEventWriter.add(
                self.session, event_type="OrderCreated", aggregate_type="order",
                aggregate_id=order_no, payload=self._created_payload(order, items),
            )
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            self._release_compensation(order_no, occupied)  # 创建失败 → 库存释放补偿
            existing = self.orders.get_by_client_request_id(data.client_request_id)
            if existing is not None:
                return self._detail(existing)  # 并发重复下单：对方已成功，幂等返回
            raise ConflictError("订单创建冲突，请重试", code=errors.DUPLICATE_OPERATION) from None
        except Exception:
            # 建单事务失败（DB 断连/锁等待超时等）但预占已提交 → 补偿释放，
            # 保证"有预占必有订单或释放"，防止幽灵预占泄漏库存。
            self.session.rollback()
            self._release_compensation(order_no, occupied)
            raise
        return self._detail(order)

    # ================= 取消订单（BUYER self） =================
    def cancel(self, user: dict, order_no: str) -> OrderActionOut:
        """买家取消自己的待支付订单；重复取消幂等；取消成功释放库存（F04）。"""
        scope = BuyerDataScope(user)
        order = self._get_order_or_404(order_no)
        if order.user_id != scope.user_id:
            raise ForbiddenError("只能取消自己的订单", code=errors.FORBIDDEN)
        if order.status != CANCELLED and order.status != PENDING_PAYMENT:
            raise ConflictError("仅待支付订单可取消", code=errors.CONFLICT)

        if order.status != CANCELLED:
            items = self.item_repo.list_by_order(order.id)
            self._transition(order, CANCELLED, operator=str(scope.user_id),
                             operator_type=OPERATOR_USER, remark="买家取消")
            # OrderCancelled Outbox（同事务，C-8）：取消是业务变化，事件与状态迁移原子提交
            OutboxEventWriter.add(
                self.session, event_type="OrderCancelled", aggregate_type="order",
                aggregate_id=order.order_no,
                payload=self._cancelled_payload(order, items, "买家取消"),
            )
            self.session.commit()
        # 库存回补（幂等）：正常取消释放；重复取消也补偿此前可能遗漏的释放
        self._release_order_stock(order)
        return OrderActionOut(order_no=order.order_no, status=order.status)

    # ================= 发货（MERCHANT，需求 5.5 F06） =================
    def ship(self, user: dict, order_no: str, data: ShipRequest) -> OrderActionOut:
        """商家发货：PENDING_SHIPMENT → SHIPPED；库存确认扣减走 Outbox 异步。

        流程（时序保证可重试）：
        1) 先调 logistics-service 创建物流单（order_no 唯一幂等）——
           失败不推进订单状态，重试发货时物流单幂等复用；
        2) 状态迁移 SHIPPED（记录 shipped_at）+ OrderShipped Outbox（含物流信息）
           同一事务提交；重复发货（已 SHIPPED）幂等直接返回。
        """
        scope = MerchantDataScope(user)
        order = self._get_order_or_404(order_no)
        if order.merchant_id != scope.merchant_id:
            raise ForbiddenError("只能发货本商户的订单", code=errors.FORBIDDEN)
        if order.status == SHIPPED:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        if order.status != PENDING_SHIPMENT:
            raise ConflictError("仅待发货订单可发货", code=errors.CONFLICT)

        # 1) 创建物流单（下游失败：404/409 透传，503 可重试；不推进状态）
        carrier = data.carrier.strip()
        tracking_no = data.tracking_no.strip()
        try:
            self.client.create_shipment(order.order_no, carrier, tracking_no,
                                        scope.merchant_id)
        except DownstreamError as exc:
            self._raise_downstream(exc)

        # 2) 状态迁移（shipped_at 由状态机维护）+ OrderShipped Outbox（含物流信息）
        self._transition(order, SHIPPED, operator=str(scope.merchant_id),
                         operator_type=OPERATOR_MERCHANT, remark="商家发货")
        items = self.item_repo.list_by_order(order.id)
        OutboxEventWriter.add(
            self.session, event_type="OrderShipped", aggregate_type="order",
            aggregate_id=order.order_no,
            payload={"order_no": order.order_no, "merchant_id": order.merchant_id,
                     "carrier": carrier, "tracking_no": tracking_no,
                     "shipped_at": order.shipped_at.isoformat() if order.shipped_at else utcnow().isoformat(),
                     "items": [{"sku_id": i.sku_id, "quantity": i.quantity} for i in items]},
        )
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=SHIPPED)

    # ================= 确认收货（BUYER self） =================
    def confirm(self, user: dict, order_no: str) -> OrderActionOut:
        """买家确认自己的待签收订单：SHIPPED → COMPLETED；重复确认幂等。"""
        scope = BuyerDataScope(user)
        order = self._get_order_or_404(order_no)
        if order.user_id != scope.user_id:
            raise ForbiddenError("只能确认自己的订单", code=errors.FORBIDDEN)
        if order.status == COMPLETED:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        if order.status != SHIPPED:
            raise ConflictError("仅已发货订单可确认收货", code=errors.CONFLICT)

        self._transition(order, COMPLETED, operator=str(scope.user_id),
                         operator_type=OPERATOR_USER, remark="买家确认收货")
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=COMPLETED)

    # ================= SYSTEM：超时取消 / 自动确认（内部端点） =================
    def timeout_cancel(self, user: dict, order_no: str) -> OrderActionOut:
        """SYSTEM 超时取消（定时任务调用）：PENDING_PAYMENT 超时 → CANCELLED + 回补。

        时序「先迁移后释放」：释放库存失败时订单已 CANCELLED，stock_released 保持 0，
        由 JobWorker 补偿扫描幂等补释放（释放成功置 1），实现失败可重试、最终一致。
        """
        order = self._get_order_or_404(order_no)
        if order.status == CANCELLED:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        if order.status != PENDING_PAYMENT:
            raise ConflictError("非待支付订单不可超时取消", code=errors.CONFLICT)

        items = self.item_repo.list_by_order(order.id)
        self._transition(order, CANCELLED, operator="SYSTEM",
                         operator_type=OPERATOR_SYSTEM, remark="超时未支付，系统取消")
        # OrderCancelled Outbox（同事务，C-8）：SYSTEM 超时取消同样发布取消事件
        OutboxEventWriter.add(
            self.session, event_type="OrderCancelled", aggregate_type="order",
            aggregate_id=order.order_no,
            payload=self._cancelled_payload(order, items, "超时未支付，系统取消"),
        )
        self.session.commit()
        self._release_order_stock(order)
        order.stock_released = True  # 释放成功标记（补偿扫描依据）
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=CANCELLED)

    def auto_confirm(self, user: dict, order_no: str) -> OrderActionOut:
        """SYSTEM 自动确认收货（定时任务调用）：SHIPPED 超时 → COMPLETED。"""
        order = self._get_order_or_404(order_no)
        if order.status == COMPLETED:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        if order.status != SHIPPED:
            raise ConflictError("仅已发货订单可自动确认", code=errors.CONFLICT)

        self._transition(order, COMPLETED, operator="SYSTEM",
                         operator_type=OPERATOR_SYSTEM, remark="超时未确认，系统自动确认")
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=COMPLETED)

    def release_stock_for_cancelled(self, order_no: str) -> None:
        """超时取消补偿（JobWorker 第二遍扫描）：CANCELLED 且未释放的订单幂等补释放。

        超时取消的时序是「先迁移后释放」——释放库存失败时订单已 CANCELLED、
        不再满足扫描条件，若不做补偿将永久丢失回补。本方法对已取消且
        stock_released=0 的订单重试释放（release 幂等），成功置 1，
        实现「释放失败可重试、最终一致」。
        """
        order = self._get_order_or_404(order_no)
        if order.status != CANCELLED or order.stock_released:
            return  # 防御：仅未释放的已取消订单允许补释放
        self._release_order_stock(order)
        order.stock_released = True
        self.session.commit()

    # ================= 支付事件消费（PaymentSucceeded） =================
    def get_for_payment(self, order_no: str) -> dict:
        """SYSTEM 内部只读查询（payment-service 验证订单；after-sale 取明细算退款）。"""
        order = self._get_order_or_404(order_no)
        items = self.item_repo.list_by_order(order.id)
        return {
            "order_no": order.order_no,
            "status": order.status,
            "user_id": order.user_id,
            "merchant_id": order.merchant_id,
            "total_amount": str(order.total_amount),
            "expire_at": order.expire_at.isoformat() if order.expire_at else None,
            # F09 售后明细快照（order_item_no/sku 维度，用于退款金额计算与库存回补）
            "items": [
                {
                    "order_item_no": it.item_no,
                    "sku_id": it.sku_id,
                    "sku_name": it.sku_name,
                    "quantity": it.quantity,
                    "unit_price": str(it.sku_price),
                    "total_price": str(it.subtotal),
                }
                for it in items
            ],
        }

    def enter_refunding(self, user: dict, order_no: str, after_sale_no: str,
                        sale_type: str) -> OrderActionOut:
        """SYSTEM 售后进入退款（F09）：订单 → REFUNDING（退款中，不可再操作）。

        合法来源：PENDING_SHIPMENT（仅退款）/ SHIPPED、COMPLETED（退货退款）。
        幂等：订单已在 REFUNDING（重复审核/重复收货）直接返回，不重复迁移。
        """
        order = self._get_order_or_404(order_no)
        if order.status == REFUNDING:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        self._transition(
            order, REFUNDING, operator="SYSTEM", operator_type=OPERATOR_SYSTEM,
            remark=f"售后处理中（{sale_type}，after_sale_no={after_sale_no}）",
        )
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=REFUNDING)

    def close_refunded(self, payload: dict) -> OrderActionOut:
        """消费 RefundCompleted（F09/C-8）：退款完成 → REFUNDING → CLOSED（终态）。

        幂等：订单已 CLOSED（重复事件/退款重试后的重复通知）直接返回，
        不重复迁移、不重复写日志；订单非 REFUNDING（如仍在正常流转）抛错进 DLQ 留痕。
        """
        order_no = payload.get("order_no")
        after_sale_no = payload.get("after_sale_no")
        order = self._get_order_or_404(order_no)
        if order.status == CLOSED:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        if order.status != REFUNDING:
            raise ConflictError(
                f"订单非退款中状态（{order.status}），拒绝退款完成事件", code=errors.CONFLICT,
            )
        self._transition(
            order, CLOSED, operator="SYSTEM", operator_type=OPERATOR_SYSTEM,
            remark=f"售后退款完成，订单关闭（after_sale_no={after_sale_no}）",
        )
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=CLOSED)

    def process_payment_succeeded(self, payload: dict) -> OrderActionOut:
        """消费 PaymentSucceeded（需求 5.4）：PENDING_PAYMENT → PENDING_SHIPMENT。

        幂等：同一事件重复投递（MQ 重试/重复回调）→ 状态机幂等直接返回，
        不重复写状态日志、不重复推进；订单非待支付（已取消等）→ 抛错进 DLQ 留痕。
        """
        order_no = payload.get("order_no")
        payment_no = payload.get("payment_no")
        order = self._get_order_or_404(order_no)
        if order.status == PENDING_SHIPMENT:
            return OrderActionOut(order_no=order.order_no, status=order.status)  # 幂等
        if order.status != PENDING_PAYMENT:
            raise ConflictError(
                f"订单非待支付状态（{order.status}），拒绝支付成功事件", code=errors.CONFLICT,
            )

        self._transition(order, PENDING_SHIPMENT, operator="SYSTEM",
                         operator_type=OPERATOR_SYSTEM,
                         remark=f"支付成功（payment_no={payment_no}）")
        self.session.commit()
        return OrderActionOut(order_no=order.order_no, status=PENDING_SHIPMENT)

    # ================= 查询（数据隔离） =================
    def query(
        self,
        user: dict,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> OrderPageOut:
        """订单列表：BUYER 只能看自己的；MERCHANT 只能看本商户的（F10）。"""
        page, page_size = self._pagination(page, page_size)
        roles = set(user.get("roles") or [])

        if ROLE_MERCHANT in roles:
            scope = MerchantDataScope(user)
            rows, total = self.orders.page(
                page=page, page_size=page_size, merchant_id=scope.merchant_id, status=status,
            )
        elif ROLE_BUYER in roles:
            scope = BuyerDataScope(user)
            rows, total = self.orders.page(
                page=page, page_size=page_size, user_id=scope.user_id, status=status,
            )
        else:
            raise ForbiddenError("无权查询订单", code=errors.FORBIDDEN)

        counts = self.item_repo.counts_by_orders([o.id for o in rows])
        return OrderPageOut(
            items=[self._list_out(o, counts.get(o.id, 0)) for o in rows],
            total=total, page=page, page_size=page_size,
        )

    def detail(self, user: dict, order_no: str) -> OrderDetailOut:
        """订单详情（含明细 + 状态流转日志 + 物流信息）；
        越权（他人订单/他商户订单）→ 403（需求 5.5：订单查询可见物流）。"""
        order = self._get_order_or_404(order_no)
        self._assert_visible(order, user)
        out = self._detail(order)
        out.shipment = self._shipment_for(order.order_no)
        return out

    def _shipment_for(self, order_no: str) -> ShipmentOut | None:
        """聚合物流信息（logistics 内部端点）：未发货返回 None；下游失败降级 None。"""
        try:
            data = self.client.get_shipment(order_no)
        except DownstreamError as exc:
            logger.warning("聚合物流信息失败 order_no=%s: %s", order_no, exc)
            return None
        if data is None:
            return None
        return ShipmentOut.model_validate(data)

    # ================= 内部辅助 =================
    def _get_sku(self, sku_id: int) -> dict:
        try:
            return self.client.get_sku(sku_id)
        except DownstreamError as exc:
            self._raise_downstream(exc)

    def _build_items(self, order: Order, snapshots: list[tuple[object, dict]]) -> list[OrderItem]:
        """构造订单明细：保存商品快照（下单时名称/价格），金额一律 Decimal。"""
        items: list[OrderItem] = []
        for i, (item, sku) in enumerate(snapshots):
            price = Decimal(sku["sku_price"])
            subtotal = price * item.quantity
            items.append(OrderItem(
                item_no=f"{order.order_no}-{i + 1:03d}",
                order_id=order.id,
                sku_id=item.sku_id,
                sku_name=sku["sku_name"],   # 商品快照
                sku_price=price,            # 商品快照
                quantity=item.quantity,
                subtotal=subtotal,
            ))
            order.total_amount += subtotal
        return items

    def _created_payload(self, order: Order, items: list[OrderItem]) -> dict:
        """OrderCreated Outbox 事件体（金额字符串化，供 MQ 消费）。"""
        return {
            "order_no": order.order_no,
            "client_request_id": order.client_request_id,
            "buyer_id": order.user_id,
            "merchant_id": order.merchant_id,
            "items": [{"sku_id": i.sku_id, "sku_name": i.sku_name,
                       "sku_price": str(i.sku_price), "quantity": i.quantity,
                       "subtotal": str(i.subtotal)} for i in items],
            "total_amount": str(order.total_amount),
            "freight_amount": str(order.freight_amount),
            "created_at": utcnow().isoformat(),
        }

    def _cancelled_payload(self, order: Order, items: list[OrderItem], reason: str) -> dict:
        """OrderCancelled Outbox 事件体（金额字符串化，供 MQ 消费）。"""
        return {
            "order_no": order.order_no,
            "client_request_id": order.client_request_id,
            "buyer_id": order.user_id,
            "merchant_id": order.merchant_id,
            "items": [{"sku_id": i.sku_id, "quantity": i.quantity} for i in items],
            "total_amount": str(order.total_amount),
            "cancelled_at": utcnow().isoformat(),
            "reason": reason,
        }

    def _transition(self, order: Order, to_status: str, *, operator: str,
                    operator_type: str, remark: str | None = None) -> Order:
        """状态迁移唯一入口：领域非法迁移 → 40900。"""
        try:
            return self.machine.transition(order, to_status, operator=operator,
                                           operator_type=operator_type, remark=remark)
        except OrderStateMachineError as exc:
            raise ConflictError(str(exc), code=errors.CONFLICT) from None

    def _release_order_stock(self, order: Order) -> None:
        """取消订单库存回补（F04）：对每个明细幂等释放。失败 → 503（可重试）。"""
        items = self.item_repo.list_by_order(order.id)
        try:
            for item in items:
                self.client.release(item.sku_id, order.order_no, item.quantity)
        except DownstreamError as exc:
            raise ServiceUnavailableError(
                f"库存释放失败: {exc.message}", code=errors.DOWNSTREAM_ERROR,
            ) from None

    def _release_compensation(self, order_no: str, occupied: list[tuple[object, dict]]) -> None:
        """创建订单失败补偿：释放已预占库存（幂等；失败仅记日志，不掩盖原错误）。"""
        for item, _sku in occupied:
            try:
                self.client.release(item.sku_id, order_no, item.quantity)
            except DownstreamError as exc:
                logger.warning("创建订单补偿释放失败 order_no=%s sku=%s: %s",
                               order_no, item.sku_id, exc)

    def _raise_downstream(self, exc: DownstreamError) -> None:
        """下游错误映射：库存不足 40910 / 不存在 404 / 状态冲突 409 透传；其余 503。"""
        if exc.code == errors.INSUFFICIENT_STOCK:
            raise ConflictError("库存不足", code=errors.INSUFFICIENT_STOCK) from None
        if exc.status_code == 409 or exc.code == errors.CONFLICT:
            raise ConflictError(exc.message or "资源状态冲突", code=errors.CONFLICT) from None
        if exc.status_code == 404 or exc.code == errors.NOT_FOUND:
            raise NotFoundError(exc.message or "资源不存在", code=errors.NOT_FOUND) from None
        raise ServiceUnavailableError(
            f"下游服务不可用: {exc.message}", code=errors.DOWNSTREAM_ERROR,
        ) from None

    def _get_order_or_404(self, order_no: str) -> Order:
        order = self.orders.get_by_order_no(order_no)
        if order is None:
            raise NotFoundError("订单不存在", code=errors.NOT_FOUND)
        return order

    def _assert_visible(self, order: Order, user: dict) -> None:
        """详情可见性：买家只见自己的订单，商家只见本商户订单（F10 越权 → 403）。"""
        roles = set(user.get("roles") or [])
        if ROLE_BUYER in roles and order.user_id == BuyerDataScope(user).user_id:
            return
        if ROLE_MERCHANT in roles and order.merchant_id == MerchantDataScope(user).merchant_id:
            return
        raise ForbiddenError("无权查看该订单", code=errors.FORBIDDEN)

    def _detail(self, order: Order) -> OrderDetailOut:
        items = self.item_repo.list_by_order(order.id)
        logs = self.status_logs.list_by_order(order.id)
        return OrderDetailOut(
            order_no=order.order_no, status=order.status,
            merchant_id=order.merchant_id,
            total_amount=order.total_amount, freight_amount=order.freight_amount,
            receiver_name=order.receiver_name, receiver_phone=mask_phone(order.receiver_phone),
            receiver_address=order.receiver_address,
            created_at=order.created_at, expire_at=order.expire_at,
            shipped_at=order.shipped_at, item_count=len(items),
            items=[OrderItemOut.model_validate(i) for i in items],
            status_logs=[OrderStatusLogOut.model_validate(l) for l in logs],
        )

    @staticmethod
    def _list_out(order: Order, item_count: int) -> OrderOut:
        return OrderOut(
            order_no=order.order_no, status=order.status,
            merchant_id=order.merchant_id,
            total_amount=order.total_amount, freight_amount=order.freight_amount,
            receiver_name=order.receiver_name, receiver_phone=mask_phone(order.receiver_phone),
            receiver_address=order.receiver_address,
            created_at=order.created_at, expire_at=order.expire_at,
            item_count=item_count,
        )

    @staticmethod
    def _pagination(page: int, page_size: int) -> tuple[int, int]:
        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)
        return page, page_size

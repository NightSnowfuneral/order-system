"""Application Service：物流用例编排（需求 5.5 发货 / 物流查询 / 状态同步）。

创建物流单（内部，order-service 发货时以 SYSTEM 身份调用）：
1. 幂等预查 order_no（一单一物流）→ 已存在直接返回（发货幂等）
2. 调 order-service 验证订单存在（404 透传），并防御校验商家归属
3. 创建物流单（status=SHIPPED，记录 shipped_at=发货时间）
4. IntegrityError 并发兜底 → 回滚重查返回已有

查询（BUYER view_self）：
- 调 order-service 验证订单归属（user_id == 当前买家），他人订单 403

状态同步（SYSTEM logistics:sync）：
- 模拟第三方物流回传：SHIPPED → IN_TRANSIT → DELIVERED（状态机推进，幂等/不可回退）
"""
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.constants import SHIPPED, new_shipment_no, utcnow
from app.domain.shipment_state_machine import ShipmentStateMachine, ShipmentStateMachineError
from app.infrastructure.repositories import ShipmentRepository
from app.infrastructure.service_client import DownstreamError, ServiceClient
from app.models.shipment import LogisticsShipment
from app.schemas.shipment import (
    ShipmentCreateOut,
    ShipmentCreateRequest,
    ShipmentOut,
    ShipmentSyncRequest,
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
from shared.security import BuyerDataScope


class LogisticsService:
    """物流应用服务（session 由 get_db 注入；client 由 get_service_client 注入）。"""

    def __init__(self, session: Session, client: ServiceClient) -> None:
        self.session = session
        self.client = client  # order-service 下游客户端（测试可替换）
        self.shipments = ShipmentRepository(session)
        self.machine = ShipmentStateMachine()

    # ================= 创建物流单（内部：order-service 发货调用） =================
    def create_shipment(self, user: dict, data: ShipmentCreateRequest) -> ShipmentCreateOut:
        """发货创建物流单：order_no 唯一幂等；验证订单存在 + 商家归属。"""
        # 1) 幂等预查：一单一物流，已存在直接返回（重复发货幂等）
        existing = self.shipments.get_by_order_no(data.order_no)
        if existing is not None:
            return self._create_out(existing, processed=False)

        # 2) 验证订单（order-service 内部端点）：存在性 + 商家归属防御校验
        order = self._get_order_or_raise(data.order_no)
        if int(order["merchant_id"]) != data.merchant_id:
            raise BadRequestError(
                f"商家归属不符: order merchant={order['merchant_id']} != {data.merchant_id}",
                code=errors.BAD_REQUEST,
            )

        # 3) 创建物流单：创建即已发货（记录发货时间）
        shipment = LogisticsShipment(
            shipment_no=new_shipment_no(),
            order_no=data.order_no,
            company=data.carrier,
            tracking_no=data.tracking_no,
            status=SHIPPED,
            shipped_at=utcnow(),
        )
        self.shipments.create(shipment)
        try:
            self.session.commit()
        except IntegrityError:
            # 并发重复发货（同 order_no 竞争 UK）：回滚后按已存在幂等返回
            self.session.rollback()
            logger.warning("并发重复发货（order_no=%s）", data.order_no)
            existing = self.shipments.get_by_order_no(data.order_no)
            if existing is None:  # 理论上不可达：UK 冲突必然已存在
                raise ConflictError("物流单创建冲突，请重试", code=errors.DUPLICATE_OPERATION) from None
            return self._create_out(existing, processed=False)
        return self._create_out(shipment, processed=True)

    # ================= 物流查询（BUYER view_self） =================
    def get(self, user: dict, order_no: str) -> ShipmentOut:
        """查询物流（只能查自己的订单）：调 order-service 验证归属。"""
        scope = BuyerDataScope(user)
        shipment = self._get_shipment_or_404(order_no)
        order = self._get_order_or_raise(order_no)
        if int(order["user_id"]) != scope.user_id:
            raise ForbiddenError("只能查询自己的物流信息", code=errors.FORBIDDEN)
        return ShipmentOut.model_validate(shipment)

    # ================= 物流状态同步（SYSTEM，模拟第三方回传） =================
    def sync(self, user: dict, order_no: str, data: ShipmentSyncRequest) -> ShipmentOut:
        """同步物流状态：SHIPPED → IN_TRANSIT → DELIVERED（幂等，不可回退）。"""
        shipment = self._get_shipment_or_404(order_no)
        try:
            self.machine.transition(shipment, data.status)
        except ShipmentStateMachineError as exc:
            raise ConflictError(str(exc), code=errors.CONFLICT) from None
        self.session.commit()
        return ShipmentOut.model_validate(shipment)

    # ================= 内部只读查询（order-service 详情聚合物流） =================
    def get_for_order(self, order_no: str) -> ShipmentOut | None:
        """内部查询物流单（未发货返回 None，order-service 详情聚合降级为 null）。"""
        return self.shipments.get_by_order_no(order_no)

    # ================= 内部辅助 =================
    def _get_order_or_raise(self, order_no: str) -> dict:
        try:
            return self.client.get_order(order_no)
        except DownstreamError as exc:
            if exc.status_code == 404 or exc.code == errors.NOT_FOUND:
                raise NotFoundError("订单不存在", code=errors.NOT_FOUND) from exc
            raise ServiceUnavailableError(
                f"order-service 调用失败: {exc.message}",
                code=errors.DOWNSTREAM_ERROR if exc.status_code >= 500 else exc.code or errors.DEPENDENCY_UNAVAILABLE,
            ) from exc

    def _get_shipment_or_404(self, order_no: str) -> LogisticsShipment:
        shipment = self.shipments.get_by_order_no(order_no)
        if shipment is None:
            raise NotFoundError(f"物流单不存在: {order_no}", code=errors.NOT_FOUND)
        return shipment

    @staticmethod
    def _create_out(shipment: LogisticsShipment, *, processed: bool) -> ShipmentCreateOut:
        return ShipmentCreateOut(
            shipment_no=shipment.shipment_no,
            order_no=shipment.order_no,
            company=shipment.company,
            tracking_no=shipment.tracking_no,
            status=shipment.status,
            shipped_at=shipment.shipped_at,
            processed=processed,
        )

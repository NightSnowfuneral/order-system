"""Application Service：库存用例编排（预占 / 释放 / 确认 / 盘点 / 查询 / 流水）。

并发与幂等设计（docs/inventory-flow.md）：
- 所有库存变动走 Repository 单条原子 UPDATE（WHERE 带分量条件），无读-改-写窗口
- 幂等键 = order_no + sku_id + op（inventory_log.biz_key 唯一约束兜底）：
  * 顺序重复：先查日志命中 → 直接返回原结果（不重复扣减/回补）
  * 并发同键：后到事务 INSERT 日志冲突 → 回滚（连同已执行的原子 UPDATE）→ 幂等返回
- 预占记录状态机（RESERVED → CONFIRMED/RELEASED）用条件 UPDATE 原子迁移，
  affected_rows=0 即竞态已被其他事务处理 → 幂等返回或 409（状态冲突）
"""
import time

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.db import utcnow

from app.domain.constants import (
    LOG_ADJUST,
    LOG_CONFIRM,
    LOG_REFUND,
    LOG_RELEASE,
    LOG_RESERVE,
    RESERVATION_CONFIRMED,
    RESERVATION_RELEASED,
    RESERVATION_RESERVED,
    assert_biz_no,
    assert_delta_not_zero,
    assert_order_no,
    assert_positive_quantity,
)
from app.infrastructure.repositories import (
    InventoryLogRepository,
    InventoryRepository,
    ReservationRepository,
)
from app.models.inventory import Inventory, InventoryLog, InventoryReservation
from app.schemas.inventory import (
    AdjustRequest,
    ConfirmRequest,
    InventoryLogPageOut,
    InventoryLogOut,
    InventoryOut,
    InventoryPageOut,
    RefundOut,
    RefundRequest,
    ReleaseRequest,
    ReservationOut,
    ReserveRequest,
)
from shared import errors
from shared.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    InternalServerError,
    NotFoundError,
)
from shared.outbox import OutboxEventWriter
from shared.security import ROLE_MERCHANT, ROLE_SYSTEM, MerchantDataScope

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class InventoryService:
    """库存应用服务（session 由 get_db 注入，事务边界 = 请求边界）。"""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.inventory = InventoryRepository(session)
        self.reservations = ReservationRepository(session)
        self.log_repo = InventoryLogRepository(session)

    # ================= 内部操作（SYSTEM，inventory:reserve/release/confirm） =================

    def occupy(self, user: dict, sku_id: int, data: ReserveRequest) -> ReservationOut:
        """库存预占：原子扣减 + 预占记录 + 流水，幂等（order_no+sku_id+occupy）。"""
        assert_order_no(data.order_no)
        assert_positive_quantity(data.quantity)
        biz_key = f"{data.order_no}+{sku_id}+{LOG_RESERVE}"

        # 1) 幂等判重：同一幂等键已成功 → 返回原结果
        if self.log_repo.get_by_biz_key(biz_key) is not None:
            return self._reservation_out(data.order_no, sku_id)

        # 2) 原子预占（available>=q 条件失败 = 库存不足；行不存在 = SKU 不存在）
        if self.inventory.occupy_atomic(sku_id, data.quantity) == 0:
            if self.inventory.get_by_sku(sku_id) is None:
                raise NotFoundError("SKU 不存在，无法预占", code=errors.NOT_FOUND)
            raise ConflictError("库存不足", code=errors.INSUFFICIENT_STOCK)

        # 3) 同事务写预占记录 + 流水（biz_key 唯一约束兜底并发同键）
        inv = self.inventory.get_by_sku(sku_id)  # 本事务已持行锁，读到修改后快照
        self.reservations.create(InventoryReservation(
            order_no=data.order_no, sku_id=sku_id, merchant_id=inv.merchant_id,
            quantity=data.quantity, status=RESERVATION_RESERVED,
        ))
        self.log_repo.create(InventoryLog(
            biz_key=biz_key, sku_id=sku_id, op_type=LOG_RESERVE,
            quantity=data.quantity,
            before_available=inv.available + data.quantity,
            after_available=inv.available,
            before_locked=inv.locked - data.quantity,
            after_locked=inv.locked,
            before_sold=inv.sold, after_sold=inv.sold,
            biz_no=data.order_no, operator="SYSTEM", remark="下单预占",
        ))
        return self._commit_returns(data.order_no, sku_id)

    def release(self, user: dict, sku_id: int, data: ReleaseRequest) -> ReservationOut:
        """库存释放（取消/超时）：locked→available，幂等；已确认扣减的预占不可释放。"""
        assert_order_no(data.order_no)
        assert_positive_quantity(data.quantity)
        biz_key = f"{data.order_no}+{sku_id}+{LOG_RELEASE}"

        if self.log_repo.get_by_biz_key(biz_key) is not None:
            return self._reservation_out(data.order_no, sku_id)

        reservation = self.reservations.get_by_order_and_sku(data.order_no, sku_id)
        if reservation is None:
            raise NotFoundError("预占记录不存在，无法释放", code=errors.NOT_FOUND)

        # 状态机原子守卫：RESERVED → RELEASED（防重复释放）
        if self.reservations.mark_status(reservation.id, RESERVATION_RESERVED,
                                         RESERVATION_RELEASED) == 0:
            current = self.reservations.get_by_order_and_sku(data.order_no, sku_id)
            if current is not None and current.status == RESERVATION_RELEASED:
                return self._reservation_out(data.order_no, sku_id)  # 并发重复释放 → 幂等成功
            raise ConflictError("预占记录已确认扣减，无法释放", code=errors.CONFLICT)

        if self.inventory.release_atomic(sku_id, data.quantity) == 0:
            # 锁定不足 = 数据不一致（原子条件保证不会发生），拒绝继续
            raise InternalServerError("库存数据不一致（锁定不足）", code=errors.INTERNAL_ERROR)

        inv = self.inventory.get_by_sku(sku_id)
        self.log_repo.create(InventoryLog(
            biz_key=biz_key, sku_id=sku_id, op_type=LOG_RELEASE,
            quantity=data.quantity,
            before_available=inv.available - data.quantity,
            after_available=inv.available,
            before_locked=inv.locked + data.quantity,
            after_locked=inv.locked,
            before_sold=inv.sold, after_sold=inv.sold,
            biz_no=data.order_no, operator="SYSTEM", remark="取消/超时释放",
        ))
        # InventoryReleased Outbox（同事务，C-8）：库存释放是业务变化，与流水/库存
        # 原子提交；仅在真实释放路径写入（幂等命中分支不发事件）
        OutboxEventWriter.add(
            self.session, event_type="InventoryReleased", aggregate_type="inventory",
            aggregate_id=data.order_no,
            payload={"order_no": data.order_no, "sku_id": sku_id,
                     "quantity": data.quantity, "released_at": utcnow().isoformat()},
        )
        return self._commit_returns(data.order_no, sku_id)

    def confirm(self, user: dict, sku_id: int, data: ConfirmRequest) -> ReservationOut:
        """库存确认扣减（发货）：locked→sold，幂等；已释放的预占不可确认。"""
        assert_order_no(data.order_no)
        assert_positive_quantity(data.quantity)
        biz_key = f"{data.order_no}+{sku_id}+{LOG_CONFIRM}"

        if self.log_repo.get_by_biz_key(biz_key) is not None:
            return self._reservation_out(data.order_no, sku_id)

        reservation = self.reservations.get_by_order_and_sku(data.order_no, sku_id)
        if reservation is None:
            raise NotFoundError("预占记录不存在，无法确认", code=errors.NOT_FOUND)

        if self.reservations.mark_status(reservation.id, RESERVATION_RESERVED,
                                         RESERVATION_CONFIRMED) == 0:
            current = self.reservations.get_by_order_and_sku(data.order_no, sku_id)
            if current is not None and current.status == RESERVATION_CONFIRMED:
                return self._reservation_out(data.order_no, sku_id)  # 并发重复确认 → 幂等成功
            raise ConflictError("预占记录已释放，无法确认", code=errors.CONFLICT)

        if self.inventory.confirm_atomic(sku_id, data.quantity) == 0:
            raise InternalServerError("库存数据不一致（锁定不足）", code=errors.INTERNAL_ERROR)

        inv = self.inventory.get_by_sku(sku_id)
        self.log_repo.create(InventoryLog(
            biz_key=biz_key, sku_id=sku_id, op_type=LOG_CONFIRM,
            quantity=data.quantity,
            before_available=inv.available, after_available=inv.available,
            before_locked=inv.locked + data.quantity,
            after_locked=inv.locked,
            before_sold=inv.sold - data.quantity,
            after_sold=inv.sold,
            biz_no=data.order_no, operator="SYSTEM", remark="发货确认扣减",
        ))
        return self._commit_returns(data.order_no, sku_id)

    def refund(self, user: dict, sku_id: int, data: RefundRequest) -> RefundOut:
        """售后退货回补（F09）：sold→available，幂等（after_sale_no+sku_id+refund）。

        仅退货退款（RETURN_REFUND）已售回补使用（此时预占记录已 CONFIRMED，
        不触碰预占状态机，只做分量回补）；仅退款（REFUND_ONLY）走 release
        （锁定库存释放，locked→available）。
        """
        assert_biz_no(data.after_sale_no)
        assert_order_no(data.order_no)
        assert_positive_quantity(data.quantity)
        biz_key = f"{data.after_sale_no}+{sku_id}+{LOG_REFUND}"

        # 1) 幂等判重：同一幂等键已成功 → 返回原结果
        if self.log_repo.get_by_biz_key(biz_key) is not None:
            return self._refund_out(data.after_sale_no, data.order_no, sku_id)

        # 2) 原子回补：sold>=q 条件失败 = 已售不足（数据不一致），拒绝
        if self.inventory.refund_atomic(sku_id, data.quantity) == 0:
            if self.inventory.get_by_sku(sku_id) is None:
                raise NotFoundError("SKU 不存在，无法回补", code=errors.NOT_FOUND)
            raise ConflictError("已售库存不足，无法回补（数据不一致）", code=errors.CONFLICT)

        # 3) 同事务写流水（biz_key 唯一约束兜底并发同键）
        inv = self.inventory.get_by_sku(sku_id)
        self.log_repo.create(InventoryLog(
            biz_key=biz_key, sku_id=sku_id, op_type=LOG_REFUND,
            quantity=data.quantity,
            before_available=inv.available - data.quantity,
            after_available=inv.available,
            before_locked=inv.locked, after_locked=inv.locked,
            before_sold=inv.sold + data.quantity,
            after_sold=inv.sold,
            biz_no=data.after_sale_no, operator="SYSTEM", remark="售后退货回补",
        ))
        return self._refund_commit_returns(data.after_sale_no, data.order_no, sku_id)

    # ================= 商家操作（inventory:view / inventory:adjust） =================

    def adjust(self, user: dict, sku_id: int, data: AdjustRequest) -> InventoryOut:
        """库存盘点/手动调整（商家高权限）：available += delta（不得为负），必须留操作记录。"""
        assert_delta_not_zero(data.delta)
        scope = MerchantDataScope(user)  # 仅商家身份

        inv = self.inventory.get_by_sku_and_merchant(sku_id, scope.merchant_id)
        if inv is None:
            raise ForbiddenError("无权操作该 SKU 库存（非本商家）", code=errors.FORBIDDEN)

        if self.inventory.adjust_atomic(sku_id, data.delta) == 0:
            raise ConflictError("调整后库存为负，不允许", code=errors.CONFLICT)

        inv = self.inventory.get_by_sku(sku_id)
        operator = str(user.get("username") or user.get("user_id") or "MERCHANT")
        biz_key = f"adjust+{sku_id}+{operator}+{int(time.time() * 1_000_000)}"
        self.log_repo.create(InventoryLog(
            biz_key=biz_key, sku_id=sku_id, op_type=LOG_ADJUST,
            quantity=data.delta,
            before_available=inv.available - data.delta,
            after_available=inv.available,
            before_locked=inv.locked, after_locked=inv.locked,
            before_sold=inv.sold, after_sold=inv.sold,
            biz_no=f"ADJUST-{sku_id}", operator=operator,
            remark=data.remark or "商家盘点调整",
        ))
        self.session.commit()
        return InventoryOut.model_validate(self.inventory.get_by_sku(sku_id))

    # ================= 查询 =================

    def query(
        self,
        user: dict,
        *,
        sku_id: int | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> InventoryPageOut:
        """库存查询：商家只见自己的（merchant_id 隔离）；SYSTEM 全量；买家无权限（权限层已挡）。"""
        page, page_size = self._pagination(page, page_size)
        merchant_id = self._resolve_merchant_or_system(user)
        rows, total = self.inventory.page(
            page=page, page_size=page_size, merchant_id=merchant_id,
            sku_id=sku_id, keyword=keyword,
        )
        return InventoryPageOut(
            items=[InventoryOut.model_validate(r) for r in rows],
            total=total, page=page, page_size=page_size,
        )

    def logs(
        self,
        user: dict,
        *,
        sku_id: int | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> InventoryLogPageOut:
        """库存流水（审计）：商家只看自己 SKU 的流水；SYSTEM 全量。"""
        page, page_size = self._pagination(page, page_size)
        merchant_id = self._resolve_merchant_or_system(user)
        items, total = self.log_repo.page_by_merchant(
            merchant_id=merchant_id, page=page, page_size=page_size, sku_id=sku_id,
        )
        return InventoryLogPageOut(
            items=[InventoryLogOut.model_validate(i) for i in items],
            total=total, page=page, page_size=page_size,
        )

    # ================= 内部辅助 =================

    def _resolve_merchant_or_system(self, user: dict) -> int | None:
        """MERCHANT → 自己的 merchant_id；SYSTEM → None（全量）；其余 → 403。"""
        roles = set(user.get("roles") or [])
        if ROLE_MERCHANT in roles:
            return MerchantDataScope(user).merchant_id
        if ROLE_SYSTEM in roles:
            return None
        raise ForbiddenError("无权查看库存", code=errors.FORBIDDEN)

    def _commit_returns(self, order_no: str, sku_id: int) -> ReservationOut:
        """提交事务；唯一约束冲突（并发同幂等键）→ 回滚并幂等返回。"""
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            return self._reservation_out(order_no, sku_id)  # 对方事务已成功，幂等返回
        return self._reservation_out(order_no, sku_id)

    def _reservation_out(self, order_no: str, sku_id: int) -> ReservationOut:
        """构造操作结果（预占记录 + 当前库存快照）。"""
        reservation = self.reservations.get_by_order_and_sku(order_no, sku_id)
        inv = self.inventory.get_by_sku(sku_id)
        if reservation is None or inv is None:
            raise BadRequestError("幂等回查失败：记录缺失", code=errors.BAD_REQUEST)
        return ReservationOut(
            order_no=order_no, sku_id=sku_id, quantity=reservation.quantity,
            status=reservation.status,
            available=inv.available, locked=inv.locked, sold=inv.sold,
        )

    def _refund_commit_returns(self, after_sale_no: str, order_no: str, sku_id: int) -> RefundOut:
        """提交退款回补事务；唯一约束冲突（并发同幂等键）→ 回滚并幂等返回。"""
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            return self._refund_out(after_sale_no, order_no, sku_id)  # 对方事务已成功，幂等返回
        return self._refund_out(after_sale_no, order_no, sku_id)

    def _refund_out(self, after_sale_no: str, order_no: str, sku_id: int) -> RefundOut:
        """构造退款回补结果（当前库存快照；数量取流水值）。"""
        inv = self.inventory.get_by_sku(sku_id)
        if inv is None:
            raise BadRequestError("幂等回查失败：记录缺失", code=errors.BAD_REQUEST)
        log = self.log_repo.get_by_biz_key(f"{after_sale_no}+{sku_id}+{LOG_REFUND}")
        return RefundOut(
            after_sale_no=after_sale_no, order_no=order_no, sku_id=sku_id,
            quantity=log.quantity if log else 0,
            available=inv.available, locked=inv.locked, sold=inv.sold,
        )

    @staticmethod
    def _pagination(page: int, page_size: int) -> tuple[int, int]:
        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)
        return page, page_size

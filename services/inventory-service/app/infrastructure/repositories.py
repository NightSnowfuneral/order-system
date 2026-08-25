"""Repository 层：库存 / 预占记录 / 流水 的数据访问。

并发红线（docs/inventory-flow.md / F03）：
- 所有库存变动是**单条条件 UPDATE 原子语句**（WHERE 带分量条件），
  禁止 SELECT → Python 判断 → UPDATE 的非原子窗口 —— 防超卖的根本保证
- 预占记录状态迁移用条件 UPDATE（RESERVED → CONFIRMED/RELEASED），
  affected_rows=0 即代表并发竞态已由其他事务处理 —— 防重复释放/确认
"""
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.inventory import Inventory, InventoryLog, InventoryReservation


class InventoryRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # ---------------- 读 ----------------
    def get_by_sku(self, sku_id: int) -> Inventory | None:
        return self.session.scalar(select(Inventory).where(Inventory.sku_id == sku_id))

    def get_by_sku_and_merchant(self, sku_id: int, merchant_id: int) -> Inventory | None:
        """数据隔离：商家只能查/调整自己的库存（他人库存不可见）。"""
        return self.session.scalar(
            select(Inventory).where(Inventory.sku_id == sku_id,
                                    Inventory.merchant_id == merchant_id)
        )

    def page(
        self,
        *,
        page: int,
        page_size: int,
        merchant_id: int | None = None,
        sku_id: int | None = None,
        keyword: str | None = None,
    ) -> tuple[list[Inventory], int]:
        """库存分页查询（merchant_id 必传：商家隔离；None = SYSTEM 全量）。"""
        stmt = select(Inventory)
        if merchant_id is not None:
            stmt = stmt.where(Inventory.merchant_id == merchant_id)
        if sku_id is not None:
            stmt = stmt.where(Inventory.sku_id == sku_id)
        if keyword:
            stmt = stmt.where(Inventory.sku_no.like(f"%{keyword}%"))
        total = self.session.scalar(
            select(func.count()).select_from(stmt.subquery())
        ) or 0
        rows = self.session.scalars(
            stmt.order_by(Inventory.sku_id).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return list(rows), total

    # ---------------- 原子变动（唯一入口，防超卖） ----------------
    def occupy_atomic(self, sku_id: int, quantity: int) -> int:
        """预占：available -= q, locked += q，WHERE available >= q。返回受影响行数（0=库存不足）。"""
        result = self.session.execute(
            update(Inventory)
            .where(Inventory.sku_id == sku_id, Inventory.available >= quantity)
            .values(
                available=Inventory.available - quantity,
                locked=Inventory.locked + quantity,
                version=Inventory.version + 1,
            )
        )
        return result.rowcount or 0

    def release_atomic(self, sku_id: int, quantity: int) -> int:
        """释放：locked -= q, available += q，WHERE locked >= q。"""
        result = self.session.execute(
            update(Inventory)
            .where(Inventory.sku_id == sku_id, Inventory.locked >= quantity)
            .values(
                locked=Inventory.locked - quantity,
                available=Inventory.available + quantity,
                version=Inventory.version + 1,
            )
        )
        return result.rowcount or 0

    def confirm_atomic(self, sku_id: int, quantity: int) -> int:
        """确认扣减：locked -= q, sold += q，WHERE locked >= q。"""
        result = self.session.execute(
            update(Inventory)
            .where(Inventory.sku_id == sku_id, Inventory.locked >= quantity)
            .values(
                locked=Inventory.locked - quantity,
                sold=Inventory.sold + quantity,
                version=Inventory.version + 1,
            )
        )
        return result.rowcount or 0

    def adjust_atomic(self, sku_id: int, delta: int) -> int:
        """盘点调整：available += delta，WHERE available + delta >= 0（调整后不得为负）。"""
        result = self.session.execute(
            update(Inventory)
            .where(Inventory.sku_id == sku_id, Inventory.available + delta >= 0)
            .values(
                available=Inventory.available + delta,
                version=Inventory.version + 1,
            )
        )
        return result.rowcount or 0

    def refund_atomic(self, sku_id: int, quantity: int) -> int:
        """售后退货回补：sold -= q, available += q，WHERE sold >= q（F09，已售回可售）。"""
        result = self.session.execute(
            update(Inventory)
            .where(Inventory.sku_id == sku_id, Inventory.sold >= quantity)
            .values(
                sold=Inventory.sold - quantity,
                available=Inventory.available + quantity,
                version=Inventory.version + 1,
            )
        )
        return result.rowcount or 0


class ReservationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_order_and_sku(self, order_no: str, sku_id: int) -> InventoryReservation | None:
        return self.session.scalar(
            select(InventoryReservation).where(
                InventoryReservation.order_no == order_no,
                InventoryReservation.sku_id == sku_id,
            )
        )

    def create(self, reservation: InventoryReservation) -> InventoryReservation:
        self.session.add(reservation)
        return reservation

    def mark_status(self, reservation_id: int, from_status: str, to_status: str) -> int:
        """状态机原子守卫：仅 from_status 可迁移到 to_status。返回受影响行数（0=已非 from_status）。"""
        result = self.session.execute(
            update(InventoryReservation)
            .where(InventoryReservation.id == reservation_id,
                   InventoryReservation.status == from_status)
            .values(status=to_status)
        )
        return result.rowcount or 0


class InventoryLogRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, log: InventoryLog) -> InventoryLog:
        self.session.add(log)
        return log

    def get_by_biz_key(self, biz_key: str) -> InventoryLog | None:
        """幂等判重：同一幂等键已成功操作过 → 返回缓存结果。"""
        return self.session.scalar(
            select(InventoryLog).where(InventoryLog.biz_key == biz_key)
        )

    def page_by_merchant(
        self,
        *,
        merchant_id: int,
        page: int,
        page_size: int,
        sku_id: int | None = None,
    ) -> tuple[list[InventoryLog], int]:
        """流水分页（商家视角）：join inventory 取商家归属与 sku_no（同库，非跨库）。"""
        stmt = (
            select(InventoryLog, Inventory.sku_no)
            .join(Inventory, Inventory.sku_id == InventoryLog.sku_id)
            .where(Inventory.merchant_id == merchant_id)
        )
        if sku_id is not None:
            stmt = stmt.where(InventoryLog.sku_id == sku_id)
        total = self.session.scalar(
            select(func.count()).select_from(stmt.subquery())
        ) or 0
        rows = self.session.execute(
            stmt.order_by(InventoryLog.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).all()
        items: list[dict[str, Any]] = []
        for log, sku_no in rows:
            item = {
                "id": log.id, "sku_id": log.sku_id, "sku_no": sku_no,
                "op_type": log.op_type, "quantity": log.quantity,
                "before_available": log.before_available, "after_available": log.after_available,
                "before_locked": log.before_locked, "after_locked": log.after_locked,
                "before_sold": log.before_sold, "after_sold": log.after_sold,
                "biz_no": log.biz_no, "operator": log.operator, "remark": log.remark,
                "created_at": log.created_at,
            }
            items.append(item)
        return items, total

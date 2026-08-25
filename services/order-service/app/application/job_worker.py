"""订单后台任务 Worker（需求 5.3 定时任务 F08，SYSTEM 身份执行）。

任务 1 超时取消：PENDING_PAYMENT 且 expire_at 已过 → CANCELLED + 释放库存
任务 2 自动确认：SHIPPED 且 shipped_at 超过 7 天 → COMPLETED

可靠性设计：
- 状态变更一律经 OrderService.timeout_cancel / auto_confirm（内部走 OrderStateMachine）
- 释放库存幂等（inventory release biz_key），重复执行无重复业务影响
- 「先迁移后释放」时序下，释放失败会导致订单已 CANCELLED 但库存未回补
  → 第二遍扫描对超时取消的单幂等补释放（release_stock_for_cancelled），
  释放失败下轮重试，最终一致
- 批量扫描 FOR UPDATE SKIP LOCKED：多调度实例并发不重复处理同一订单
- 单订单失败只记日志不阻塞批次；条件仍满足时下轮自动重试
"""
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application.order_service import OrderService
from app.config import get_settings
from app.domain.constants import CANCELLED, COMPLETED, PENDING_PAYMENT, SHIPPED
from app.infrastructure.db import db
from app.infrastructure.service_client import ServiceClient
from app.models.order import Order, OrderStatusLog
from shared.db import utcnow

logger = logging.getLogger(__name__)

# SYSTEM 服务身份（service identity）：定时任务不允许使用 BUYER/MERCHANT 身份
SYSTEM_USER = {"user_id": 999, "username": "system", "roles": ["SYSTEM"]}


class OrderJobWorker:
    """订单后台任务 Worker：批量扫描 + 逐单处理（状态机 / 幂等释放）。"""

    def __init__(self, client: ServiceClient) -> None:
        self.client = client

    # ---------------- 任务 1：待支付超时取消 ----------------
    def run_cancel_expired(self, now=None) -> int:
        """超时取消全部到期订单（幂等可重入），返回处理订单数。

        第一遍：PENDING_PAYMENT + expire_at < now → 迁移 CANCELLED + 释放库存；
        第二遍：CANCELLED（超时取消标记）→ 幂等补释放（上一轮释放失败的补偿）。
        """
        now = now or utcnow()
        processed = 0
        with db.session_scope() as session:
            service = OrderService(session, self.client)
            processed += self._cancel_expired_once(session, service, now)
            processed += self._compensate_release(session, service, now)
        return processed

    def _cancel_expired_once(self, session: Session, service: OrderService, now) -> int:
        expired = session.execute(
            select(Order)
            .where(Order.status == PENDING_PAYMENT, Order.expire_at < now)
            .with_for_update(skip_locked=True)
        ).scalars().all()
        processed = 0
        for order in expired:
            try:
                service.timeout_cancel(SYSTEM_USER, order.order_no)
                processed += 1
            except Exception as exc:  # noqa: BLE001 —— 单订单失败不阻塞批次，下轮重试
                logger.warning("超时取消失败 order_no=%s: %s", order.order_no, exc)
                session.rollback()
        return processed

    def _compensate_release(self, session: Session, service: OrderService, now) -> int:
        """补偿：超时取消（状态日志标记）且库存未释放（stock_released=0）的单，幂等补释放。"""
        timeout_cancelled = session.execute(
            select(Order)
            .where(Order.status == CANCELLED, Order.expire_at < now,
                   Order.stock_released.is_(False),
                   Order.id.in_(
                       select(OrderStatusLog.order_id).where(
                           OrderStatusLog.to_status == CANCELLED,
                           OrderStatusLog.remark.like("%超时%"),
                       )
                   ))
            .with_for_update(skip_locked=True)
        ).scalars().all()
        processed = 0
        for order in timeout_cancelled:
            try:
                service.release_stock_for_cancelled(order.order_no)
                processed += 1
            except Exception as exc:  # noqa: BLE001 —— 释放失败下轮继续补偿
                logger.warning("超时取消库存补偿失败 order_no=%s: %s", order.order_no, exc)
                session.rollback()
        return processed

    # ---------------- 任务 2：发货超时自动确认 ----------------
    def run_auto_confirm(self, now=None) -> int:
        """自动确认收货：SHIPPED 且 shipped_at 距今超过 7 天 → COMPLETED（幂等）。"""
        now = now or utcnow()
        cutoff = now - timedelta(days=get_settings().auto_confirm_days)
        processed = 0
        with db.session_scope() as session:
            service = OrderService(session, self.client)
            overdue = session.execute(
                select(Order)
                .where(Order.status == SHIPPED, Order.shipped_at <= cutoff)
                .with_for_update(skip_locked=True)
            ).scalars().all()
            for order in overdue:
                try:
                    service.auto_confirm(SYSTEM_USER, order.order_no)
                    processed += 1
                except Exception as exc:  # noqa: BLE001 —— 单订单失败不阻塞批次，下轮重试
                    logger.warning("自动确认失败 order_no=%s: %s", order.order_no, exc)
                    session.rollback()
        return processed

    # ---------------- 定时调度入口 ----------------
    def run_all(self, now=None) -> dict:
        """执行一轮全部任务（Scheduler 定时 / 手动触发共用），返回各任务处理数。"""
        return {
            "cancel_expired": self.run_cancel_expired(now),
            "auto_confirm": self.run_auto_confirm(now),
        }

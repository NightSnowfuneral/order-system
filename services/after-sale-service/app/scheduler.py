"""售后任务调度器（F09 退款重试）：REFUNDING 超时未推进 → 自动重试退款。

与 order-service 的 OrderJobScheduler 同模式：后台轮询线程 + 可手动触发
（POST /api/v1/internal/after-sales/refund-retry），共享同一 AfterSaleService。
退款各步骤幂等（payment_refunds.after_sale_no 唯一 / 库存回补 biz_key 唯一 /
订单状态机幂等），重复执行不产生重复业务影响。
"""
import threading
import time

from sqlalchemy.orm import Session

from app.application.after_sale_service import AfterSaleService
from app.infrastructure.db import db
from app.infrastructure.service_client import ServiceClient
from shared.logging_config import logger

# 调度器内部身份（仅日志用；服务端权限由下游端点校验 SYSTEM token）
SYSTEM_USER = {"user_id": 999, "username": "after-sale-service", "roles": ["SYSTEM"],
               "permissions": [], "merchant_id": None}


class AfterSaleRefundScheduler:
    """退款重试调度器：周期扫描超时未推进的退款并重试（SYSTEM 身份）。"""

    def __init__(self, client: ServiceClient, interval: float,
                 retry_delay: float) -> None:
        self.client = client
        self.interval = interval
        self.retry_delay = retry_delay
        self._stop = threading.Event()

    def start(self) -> None:
        thread = threading.Thread(target=self._run, name="after-sale-refund-scheduler",
                                  daemon=True)
        thread.start()
        logger.info("售后退款重试调度器启动（interval=%ss, delay=%ss）",
                    self.interval, self.retry_delay)

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 —— 单轮异常不退出调度线程
                logger.warning("退款重试调度单轮异常: %s", exc)
            time.sleep(self.interval)

    def run_once(self) -> int:
        """单轮扫描（手动触发与后台共用同一逻辑，保证行为一致）。"""
        with db.session_scope() as session:
            session: Session
            return AfterSaleService(session, self.client).retry_refunds(
                SYSTEM_USER, delay_seconds=self.retry_delay,
            )

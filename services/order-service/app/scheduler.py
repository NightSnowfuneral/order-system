"""订单任务调度器（可测试设计：逻辑与调度解耦）。

- OrderJobWorker 承担全部业务逻辑（纯函数式 run_all，测试直接调用）
- OrderJobScheduler 只负责周期性触发：run_once() 手动执行一轮（测试/手动触发共用），
  后台线程用 Event.wait(interval) 等待（可中断、interval 可注入），非不可控的 sleep 循环
- 定时执行与手动触发（internal API）共享同一 run_once 入口，行为一致
"""
import logging
import threading

from app.application.job_worker import OrderJobWorker

logger = logging.getLogger(__name__)


class OrderJobScheduler:
    """订单任务调度器：定时（后台线程）+ 手动（run_once）双入口。"""

    def __init__(self, worker: OrderJobWorker, interval_seconds: float = 60.0) -> None:
        self.worker = worker
        self.interval = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self, now=None) -> dict:
        """手动执行一轮任务（测试 / 手动触发共用），返回各任务处理数。"""
        return self.worker.run_all(now)

    def start(self) -> None:
        """启动定时调度后台线程（daemon：进程退出自动结束；幂等）。"""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="order-job-scheduler",
                                        daemon=True)
        self._thread.start()
        logger.info("订单任务调度器启动（interval=%ss）", self.interval)

    def stop(self) -> None:
        """停止调度线程（可中断等待，立即返回）。"""
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 —— 单轮失败不退出，下轮重试
                logger.warning("定时任务单轮异常: %s", exc)

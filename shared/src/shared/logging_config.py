"""基础日志：统一格式（时间 / 级别 / 服务名 / request_id / 消息），按环境配置级别。

用法：
    from shared.logging_config import setup_logging, logger
    setup_logging("order-service")
    logger.info("...")
"""
import logging
import sys

from shared.middleware import get_request_id

logger = logging.getLogger("app")


class RequestIDFilter(logging.Filter):
    """为每条日志附加当前请求的 request_id。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        return True


def setup_logging(service_name: str, level: str = "INFO") -> None:
    """初始化根日志配置（幂等，可重复调用）。"""
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | request_id=%(request_id)s | %(message)s"
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(fmt)
    handler.addFilter(RequestIDFilter())

    root = logging.getLogger()
    root.setLevel(level.upper())
    # 避免重复添加 handler
    for h in root.handlers[:]:
        root.removeHandler(h)
    root.addHandler(handler)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logger.setLevel(level.upper())

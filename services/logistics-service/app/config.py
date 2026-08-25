"""logistics-service 配置：共享基类 + 下游服务地址（服务间 REST 调用）。

服务边界（阶段0 规则）：logistics-service 通过 REST 调 order-service 内部端点
（查询/发货时验证订单存在与归属），禁止跨库数据库访问。
"""
from shared.config import BaseServiceSettings


class LogisticsSettings(BaseServiceSettings):
    """物流服务配置。"""

    # 下游服务地址（pydantic-settings 按字段名读环境变量）
    order_service_url: str = "http://127.0.0.1:8003"
    # 下游调用超时（秒）
    downstream_timeout: float = 3.0


def get_settings() -> LogisticsSettings:
    """物流服务设置（环境变量优先，测试通过 conftest 注入）。"""
    return LogisticsSettings(app_name="logistics-service")

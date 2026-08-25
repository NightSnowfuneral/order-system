"""统一配置基类：各服务 Settings 继承 BaseSettings 并补充自身配置。"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseServiceSettings(BaseSettings):
    """服务通用配置（环境变量优先，支持 .env 文件）。

    数据库边界：db_url 由各服务环境变量注入（如 ORDER_DB_URL），
    每个服务只配置自己的 schema 连接串 —— 禁止跨服务数据库连接。
    """

    # 服务标识
    app_name: str = "service"
    app_version: str = "0.1.0"

    # 运行环境
    env: str = "dev"  # dev / test / prod
    debug: bool = False
    log_level: str = "INFO"

    # 服务间内部调用凭证（service_token，见 docs/permission-model.md）
    service_token: str = "dev-service-token"

    # ---- 数据库（按服务注入各自的 schema 连接串）----
    db_url: str = ""  # 例如 mysql+pymysql://order:xxx@127.0.0.1:3307/order_db?charset=utf8mb4
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle: int = 3600

    # ---- Redis（只读缓存 / 锁 / 幂等辅助；不做库存一致性数据源）----
    redis_url: str = "redis://127.0.0.1:6379/0"

    # ---- RabbitMQ ----
    rabbitmq_url: str = "amqp://app:app123@127.0.0.1:5672/%2F"

    # ---- JWT（见 docs/permission-model.md 第五节）----
    jwt_secret: str = "dev-jwt-secret"
    jwt_expire_seconds: int = 7200

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)


def get_settings(service_name: str) -> BaseServiceSettings:
    """便捷工厂：按服务名读取配置（各服务可覆盖实现）。"""
    return BaseServiceSettings(app_name=service_name)

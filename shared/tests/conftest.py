"""基础设施测试公共 fixtures。

- MySQL：127.0.0.1:3307 root/root123（docker compose，测试用 gateway_db 并只操作临时表）
- Redis：127.0.0.1:6379（docker compose）
- RabbitMQ：127.0.0.1:5672 app/app123（docker compose）
"""
import uuid

import pytest

MYSQL_URL = "mysql+pymysql://root:root123@127.0.0.1:3307/gateway_db?charset=utf8mb4"
REDIS_URL = "redis://127.0.0.1:6379/0"
RABBITMQ_URL = "amqp://app:app123@127.0.0.1:5672/%2F"


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture(scope="session")
def db_manager():
    from shared.db import DBManager

    mgr = DBManager(MYSQL_URL, pool_size=2, max_overflow=5)
    yield mgr
    mgr.dispose()


@pytest.fixture(scope="session")
def redis_manager():
    from shared.redis import RedisManager

    r = RedisManager(REDIS_URL)
    if not r.ping():
        pytest.skip("Redis 不可达，请先 docker compose up -d redis")
    yield r
    r.close()


@pytest.fixture(scope="session")
def publisher():
    from shared.rabbitmq import RabbitMQPublisher

    p = RabbitMQPublisher(RABBITMQ_URL)
    yield p
    p.close()


@pytest.fixture(scope="session")
def base_settings():
    from shared.config import BaseServiceSettings

    return BaseServiceSettings(
        app_name="shared-test",
        db_url=MYSQL_URL,
        redis_url=REDIS_URL,
        rabbitmq_url=RABBITMQ_URL,
        jwt_secret="test-jwt-secret",
        service_token="test-service-token",
    )

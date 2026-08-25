"""幂等基础组件（Idempotency-Key）。

用法（写接口）：
    1. 请求头带 Idempotency-Key（客户端生成，同一次业务重试复用同一 key）
    2. guard.try_acquire(key) 抢占：成功 → 首次请求，执行业务
    3. 业务执行中，数据库**唯一约束兜底**（如 orders.client_request_id 唯一）
    4. 完成后 guard.cache_response(key, result)；业务失败 → guard.release(key) 允许重试
    5. 重复请求：try_acquire 返回 False 且有缓存响应 → 直接重放响应（不重复执行业务）

两层保障：
- Redis SETNX：快速拦截并发/重复请求（辅助层，Redis 故障时降级为放行，靠 DB 兜底）
- 数据库唯一约束：最终一致性兜底（orders.client_request_id、inventory_log.biz_key 等）
"""
from typing import Any

from shared.logging_config import logger
from shared.redis import RedisManager


class IdempotencyGuard:
    """基于 Redis SETNX 的请求幂等组件。

    key 命名：idem:<服务>:<Idempotency-Key>（业务方可传完整 key 或前缀）。
    """

    def __init__(self, redis: RedisManager, ttl: int = 3600, prefix: str = "idem") -> None:
        self.redis = redis
        self.ttl = ttl
        self.prefix = prefix

    def _key(self, key: str) -> str:
        return f"{self.prefix}:{key}"

    def try_acquire(self, key: str) -> bool:
        """抢占幂等键。True=首次请求；False=重复请求（进行中或已缓存）。"""
        acquired = self.redis.set_if_absent(self._key(key), "pending", ttl=self.ttl)
        if not acquired:
            logger.info("幂等键冲突（重复请求）: %s", key)
        return acquired

    def cache_response(self, key: str, data: Any) -> None:
        """记录首次请求的响应，供重复请求重放。"""
        self.redis.set_json(self._key(key), {"data": data}, ttl=self.ttl)

    def get_cached(self, key: str) -> Any | None:
        """读取已缓存的首次响应（重复请求直接返回）。"""
        cached = self.redis.get_json(self._key(key))
        if cached is None or cached.get("data") is None:
            return None
        return cached["data"]

    def has_cached(self, key: str) -> bool:
        return self.redis.get(self._key(key)) not in (None, "pending")

    def release(self, key: str) -> None:
        """业务执行失败时释放幂等键，允许客户端重试。"""
        self.redis.delete(self._key(key))

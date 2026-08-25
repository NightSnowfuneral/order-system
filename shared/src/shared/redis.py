"""Redis 基础设施：连接管理 + 常用原语。

边界（见 docs/architecture.md / docs/consistency.md）：
- Redis 仅用于**只读缓存、分布式锁、幂等辅助**。
- **禁止**把 Redis 作为库存/订单等业务数据的最终一致性依据 —— MySQL 才是最终数据源。
"""
import contextlib
import time
from typing import Any, Iterator

import redis as redis_py

from shared.logging_config import logger


class RedisManager:
    """Redis 客户端封装（同步，FastAPI 线程池模型下直接使用）。"""

    def __init__(
        self,
        url: str = "redis://127.0.0.1:6379/0",
        decode_responses: bool = True,
        socket_timeout: float = 3.0,
        socket_connect_timeout: float = 3.0,
    ) -> None:
        self.url = url
        self.client: redis_py.Redis = redis_py.Redis.from_url(
            url,
            decode_responses=decode_responses,
            socket_timeout=socket_timeout,
            socket_connect_timeout=socket_connect_timeout,
            health_check_interval=30,
        )
        logger.info("RedisManager 初始化: %s", url)

    # ---------------- 基础 ----------------
    def ping(self) -> bool:
        return bool(self.client.ping())

    def get(self, key: str) -> Any:
        return self.client.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.client.set(key, value, ex=ex)

    def delete(self, *keys: str) -> None:
        self.client.delete(*keys)

    # ---------------- 缓存（只读缓存，不做一致性依据） ----------------
    def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        """写入 JSON 缓存（ttl 秒）。"""
        import json

        self.client.set(key, json.dumps(value, ensure_ascii=False, default=str), ex=ttl)

    def get_json(self, key: str) -> Any | None:
        """读取 JSON 缓存；值非 JSON（如幂等占位 pending）时返回 None。"""
        import json

        raw = self.client.get(key)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None

    # ---------------- 幂等辅助（SETNX 原子占用） ----------------
    def set_if_absent(self, key: str, value: str = "1", ttl: int | None = None) -> bool:
        """SET NX EX：仅在键不存在时写入；返回是否抢占成功（幂等去重的基础原语）。"""
        return bool(self.client.set(key, value, nx=True, ex=ttl))

    # ---------------- 分布式锁（辅助并发控制，非一致性依据） ----------------
    @contextlib.contextmanager
    def lock(self, name: str, timeout: float = 30.0, acquire_timeout: float = 5.0) -> Iterator[None]:
        """基于 SET NX PX 的互斥锁上下文。

        - timeout：锁自动过期秒数（防止持有者崩溃导致死锁）
        - acquire_timeout：获取锁的最长等待秒数，超时抛 TimeoutError
        """
        lock_key = f"lock:{name}"
        token = f"{time.time_ns()}"
        deadline = time.monotonic() + acquire_timeout
        while not self.client.set(lock_key, token, nx=True, px=int(timeout * 1000)):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"获取锁超时: {name}")
            time.sleep(0.02)
        try:
            yield
        finally:
            # 仅当仍持有（token 匹配）才释放，避免误删他人锁
            if self.client.get(lock_key) == token:
                self.client.delete(lock_key)

    def close(self) -> None:
        self.client.close()

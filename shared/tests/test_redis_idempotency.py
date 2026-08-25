"""Redis 客户端 + 幂等组件集成测试（真实 Redis）。"""
import threading
import time
import uuid

import pytest

from shared.idempotency import IdempotencyGuard
from shared.redis import RedisManager


def uniq(prefix: str) -> str:
    return f"test-{prefix}-{uuid.uuid4().hex[:10]}"


def test_redis_ping_and_cache(redis_manager: RedisManager):
    assert redis_manager.ping()
    key = uniq("cache")
    redis_manager.set_json(key, {"a": 1, "b": "中文"}, ttl=60)
    assert redis_manager.get_json(key) == {"a": 1, "b": "中文"}
    redis_manager.delete(key)
    assert redis_manager.get_json(key) is None


def test_set_if_absent_atomic(redis_manager: RedisManager):
    key = uniq("nx")
    assert redis_manager.set_if_absent(key, "1", ttl=60) is True
    assert redis_manager.set_if_absent(key, "2", ttl=60) is False  # 已存在，无法抢占
    assert redis_manager.get(key) == "1"
    redis_manager.delete(key)


def test_distributed_lock_exclusive(redis_manager: RedisManager):
    """锁互斥：临界区按时间戳不重叠（线程启动顺序不定，只断言互斥）。"""
    lock_name = uniq("lock")
    spans: list[tuple[float, float]] = []

    def holder():
        with redis_manager.lock(lock_name, timeout=30):
            # 只记录临界区时间戳（获取锁前的等待时间不算）
            spans.append((time.monotonic(), time.monotonic() + 0.08))
            time.sleep(0.08)  # 持锁期间另一线程必须阻塞

    threads = [threading.Thread(target=holder) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(spans) == 3
    # 任意两个临界区时间区间不得重叠
    for i in range(len(spans)):
        for j in range(i + 1, len(spans)):
            a, b = spans[i], spans[j]
            assert max(a[0], b[0]) >= min(a[1], b[1]), f"锁未互斥: {a} vs {b}"


def test_lock_acquire_timeout(redis_manager: RedisManager):
    lock_name = uniq("lock-busy")
    with redis_manager.lock(lock_name, timeout=30):
        with pytest.raises(TimeoutError):
            with redis_manager.lock(lock_name, timeout=5, acquire_timeout=0.2):
                pass


# ---------------- 幂等组件 ----------------
def test_idempotency_guard_flow(redis_manager: RedisManager):
    guard = IdempotencyGuard(redis_manager, ttl=60, prefix="test-idem")
    key = uniq("req")

    assert guard.try_acquire(key) is True   # 首次
    assert guard.try_acquire(key) is False  # 重复请求被拦
    assert guard.get_cached(key) is None
    guard.cache_response(key, {"order_no": "SO001"})
    assert guard.has_cached(key)
    assert guard.get_cached(key) == {"order_no": "SO001"}
    redis_manager.delete(guard._key(key))


def test_idempotency_guard_release_allows_retry(redis_manager: RedisManager):
    guard = IdempotencyGuard(redis_manager, ttl=60, prefix="test-idem")
    key = uniq("req-fail")
    assert guard.try_acquire(key) is True
    guard.release(key)  # 业务失败释放，允许客户端重试
    assert guard.try_acquire(key) is True
    redis_manager.delete(guard._key(key))

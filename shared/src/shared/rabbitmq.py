"""RabbitMQ 基础设施：Publisher（publisher confirm）+ Consumer（ack / 重试 / DLQ / 幂等）。

消息规范（事件消息，见 docs/consistency.md）：
- 必须携带 event_id（消费幂等键，UUID）与 trace_id（链路追踪，继承请求 request_id）。
- publisher.publish 校验缺失即拒绝发布（ValueError）。

可靠性保证：
- Publisher：publisher confirm —— confirm 模式下 basic_publish 同步等待 broker 确认，
  broker nack / 未路由 / 断连均视为发布失败（重试/落 Outbox 重投）。
- Consumer：手动 ack；处理失败指数退避后 nack(requeue=True) —— 消息留在 broker，
  进程崩溃不丢失（恢复后由 broker 重新投递，x-retry-count 头累计重试次数）；
  超过 max_retries 投递 DLQ（<queue>.dlq）—— **不允许无限重试**。
- 消费幂等：Redis 幂等键（<prefix>:consumed:{event_id}）在**处理成功后**写入；
  重复消息（同 event_id 已成功）直接 ack 跳过。失败重试不占幂等键（必须可再次执行），
  因此不用 SETNX 提前占位（claim 后崩溃会使重投被误跳过而丢消息）。
  （Redis 为辅助层，故障时降级放行 —— at-least-once + 业务表唯一约束兜底。）

线程模型：pika BlockingConnection 非线程安全，publisher / consumer 各占一个连接，
单线程使用（FastAPI 线程池下 publisher 请加锁或每线程实例）。
"""
import json
import logging
import threading
import time
import uuid
from typing import Any, Callable

import pika
from pika.exceptions import AMQPConnectionError, ChannelWrongStateError, UnroutableError

from shared.logging_config import logger
from shared.middleware import request_id_var

# 消息重试元数据头
RETRY_COUNT_HEADER = "x-retry-count"
RETRY_AT_HEADER = "x-retry-at"  # 重投时刻（epoch 秒），供未来 retry-worker 使用

DEFAULT_EXCHANGE = ""  # 直连队列（业务阶段可声明 topic/fanout exchange 后显式发布）


class RabbitMQPublisher:
    """可靠发布器：publisher confirm。

    用法：
        pub = RabbitMQPublisher(settings.rabbitmq_url, app_name="order-service")
        pub.declare_exchange("order.events", "topic")
        ok = pub.publish("order.events", "order.created", build_message(...))
    """

    def __init__(self, url: str, app_name: str = "shared", connect_timeout: float = 10.0) -> None:
        self.url = url
        self.app_name = app_name
        self.connect_timeout = connect_timeout
        self._connection: pika.BlockingConnection | None = None
        self._channel: pika.adapters.blocking_connection.BlockingChannel | None = None
        self._lock = threading.Lock()
        self._declared_exchanges: set[str] = set()
        self._declared_queues: set[str] = set()

    # ---------------- 连接管理 ----------------
    def _ensure_connection(self) -> None:
        if self._connection and self._connection.is_open:
            return
        params = pika.URLParameters(self.url)
        params.heartbeat = 60
        self._connection = pika.BlockingConnection(params)
        self._channel = self._connection.channel()
        # 开启 publisher confirm：开启后 basic_publish 自身阻塞等待 broker 确认
        self._channel.confirm_delivery()
        logger.info("RabbitMQPublisher 已连接: %s", self.url)

    def declare_exchange(self, exchange: str, exchange_type: str = "topic", durable: bool = True) -> None:
        with self._lock:
            if exchange in self._declared_exchanges:
                return
            self._ensure_connection()
            assert self._channel is not None
            self._channel.exchange_declare(exchange=exchange, exchange_type=exchange_type, durable=durable)
            self._declared_exchanges.add(exchange)

    def declare_queue(self, queue: str, durable: bool = True) -> None:
        """声明直连队列（默认 exchange 发布目标，见 OutboxRelay 契约）。

        mandatory=True 发布到未声明队列会触发 UnroutableError 被当作投递失败，
        发布前必须声明目标队列。
        """
        with self._lock:
            if queue in self._declared_queues:
                return
            self._ensure_connection()
            assert self._channel is not None
            self._channel.queue_declare(queue=queue, durable=durable)
            self._declared_queues.add(queue)

    def publish(self, exchange: str, routing_key: str, message: dict) -> bool:
        """发布事件（阻塞等待 broker confirm）。

        - 校验 event_id / trace_id 必带
        - 返回 True=broker 已确认；抛出异常=发布失败（调用方决定重试/Outbox 退避）
        """
        if not message.get("event_id") or not message.get("trace_id"):
            raise ValueError("消息必须携带 event_id 与 trace_id（消费幂等 + 链路追踪）")
        with self._lock:
            self._ensure_connection()
            assert self._channel is not None
            body = json.dumps(message, ensure_ascii=False, default=str)
            props = pika.BasicProperties(
                content_type="application/json",
                message_id=message["event_id"],
                timestamp=int(time.time()),
            )
            self._channel.basic_publish(
                exchange=exchange,
                routing_key=routing_key,
                body=body,
                properties=props,
                mandatory=True,  # 路由不到（无 queue 绑定）时触发 confirm 失败
            )
            # pika 1.4.4：confirm 模式下 basic_publish 同步等待 broker 确认，
            # broker nack → NackError，未路由（mandatory）→ UnroutableError，
            # 断连/超时 → AMQPConnectionError/TimeoutException —— 均视为发布失败。
        return True

    def close(self) -> None:
        with self._lock:
            if self._channel and self._channel.is_open:
                self._channel.close()
            if self._connection and self._connection.is_open:
                self._connection.close()
            self._channel = None
            self._connection = None


class RedisIdempotencyStore:
    """基于 Redis 的消费幂等存储（辅助层；DB 唯一约束为最终兜底）。

    幂等键**只在处理成功后写入**（不做处理前 SETNX 占位）：
    - 重复消息（同 event_id 已成功）→ 命中键直接跳过；
    - 失败重试的消息 → 键不存在，可再次执行（必须可重试）；
    - 若用 SETNX 提前占位，处理中崩溃后重投会被幂等键误跳过 → 丢消息。
    并发重复投递（check-then-act 竞态）下可能双执行 → at-least-once，
    正确性由业务侧状态机 / DB 唯一约束兜底。
    """

    def __init__(self, redis: Any, ttl: int = 86400, prefix: str = "consumed") -> None:
        self.redis = redis
        self.ttl = ttl
        self.prefix = prefix

    def _key(self, event_id: str) -> str:
        return f"{self.prefix}:{event_id}"

    def is_processed(self, event_id: str) -> bool:
        """已处理过（存在幂等键）。Redis 故障时返回 False 放行（at-least-once，DB 兜底）。"""
        try:
            return self.redis.client.exists(self._key(event_id)) == 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("幂等检查降级放行（Redis 不可用）: %s", exc)
            return False

    def mark_processed(self, event_id: str) -> None:
        try:
            self.redis.client.set(self._key(event_id), "1", ex=self.ttl)
        except Exception as exc:  # noqa: BLE001
            logger.warning("幂等标记失败（Redis 不可用）: %s", exc)


class RabbitMQConsumer:
    """可靠消费者：手动 ack + 有限重试 + DLQ + 幂等去重。

    handler(message: dict) -> None：处理逻辑；抛异常视为失败。
    失败 → nack(requeue=False) → 指数退避重投主队列（x-retry-count 递增）→ 超限进 DLQ。

    用法：
        consumer = RabbitMQConsumer(url, "order.events.queue", handle, idempotency_store=store)
        consumer.declare_queue("order.events.queue")
        consumer.start()   # 阻塞（放在独立线程/进程）
    """

    def __init__(
        self,
        url: str,
        queue: str,
        handler: Callable[[dict], None],
        app_name: str = "shared",
        idempotency_store: RedisIdempotencyStore | None = None,
        prefetch: int = 10,
        max_retries: int = 3,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
    ) -> None:
        self.url = url
        self.queue = queue
        self.handler = handler
        self.app_name = app_name
        self.idempotency_store = idempotency_store
        self.prefetch = prefetch
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.dlq_queue = f"{queue}.dlq"
        self._connection: pika.BlockingConnection | None = None
        self._channel: pika.adapters.blocking_connection.BlockingChannel | None = None
        self._stop_flag = threading.Event()
        # requeue 重试计数（内存，按 event_id）：broker requeue 保留消息 headers 不变，
        # x-retry-count 无法自动递增，故在消费端计数 —— 单服务单消费线程下准确；
        # 进程重启计数归零 → 允许重新完整重试（有界，非无限）。成功/幂等命中时清除。
        self._retry_counts: dict[str, int] = {}

    # ---------------- 队列声明 ----------------
    def declare_queue(self, queue: str | None = None, durable: bool = True) -> None:
        self._ensure_connection()
        assert self._channel is not None
        self._channel.queue_declare(queue=queue or self.queue, durable=durable)
        self._channel.queue_declare(queue=self.dlq_queue, durable=durable)
        self._channel.basic_qos(prefetch_count=self.prefetch)

    def _ensure_connection(self) -> None:
        if self._connection and self._connection.is_open:
            return
        params = pika.URLParameters(self.url)
        params.heartbeat = 60
        self._connection = pika.BlockingConnection(params)
        self._channel = self._connection.channel()

    # ---------------- 消费主循环 ----------------
    def start(self) -> None:
        """阻塞消费（调用方放独立线程/进程）。Ctrl-C 或 stop() 退出。"""
        logger.info("消费者启动: %s (max_retries=%d, dlq=%s)", self.queue, self.max_retries, self.dlq_queue)
        self._stop_flag.clear()
        while not self._stop_flag.is_set():
            try:
                self._ensure_connection()
                assert self._channel is not None
                self._channel.basic_qos(prefetch_count=self.prefetch)
                self._channel.basic_consume(self.queue, on_message_callback=self._on_message)
                self._channel.start_consuming()
            except KeyboardInterrupt:
                break
            except (AMQPConnectionError, ChannelWrongStateError) as exc:
                logger.warning("消费者连接断开，3s 后重连: %s", exc)
                self._close_conn()
                time.sleep(3)
            except Exception as exc:  # noqa: BLE001
                # pika 派发层偶发异常（如跨线程 stop 竞态）→ 重建连接继续消费（设计上即断线自愈）
                logger.warning("消费者异常，3s 后重连: %s", exc)
                self._close_conn()
                time.sleep(3)

    def stop(self) -> None:
        self._stop_flag.set()
        if self._channel and self._channel.is_open:
            try:
                self._channel.stop_consuming()
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 消息处理 ----------------
    def _on_message(self, channel, method, properties, body) -> None:  # noqa: ANN001
        try:
            message = json.loads(body)
        except json.JSONDecodeError:
            logger.error("消息体非法 JSON，直接进 DLQ: %s", body[:200])
            self._to_dlq(channel, method, body, reason="invalid-json", retry_count=0)
            return

        event_id = message.get("event_id")
        trace_id = message.get("trace_id")
        if not event_id or not trace_id:
            logger.error("消息缺少 event_id/trace_id，直接进 DLQ: %s", message)
            self._to_dlq(channel, method, body, reason="missing-id", retry_count=0)
            return

        # 幂等去重：已成功处理过的事件直接 ack（不重复执行）
        if self.idempotency_store and self.idempotency_store.is_processed(event_id):
            self._retry_counts.pop(event_id, None)
            channel.basic_ack(delivery_tag=method.delivery_tag)
            return

        # trace_id 续链：消费处理期间日志与业务动作继承事件链路（全链路可追踪）
        request_id_var.set(trace_id)

        try:
            self.handler(message)
        except Exception as exc:  # noqa: BLE001
            logger.exception("消息处理失败: event_id=%s", event_id)
            retry_count = self._retry_counts.get(event_id, 0)
            if retry_count < self.max_retries:
                # 指数退避后 requeue：消息留在 broker，进程崩溃不丢（恢复后由 broker 重投）；
                # 重试计数在消费端内存累计（requeue 保留 headers，x-retry-count 不会自动递增）。
                self._retry_counts[event_id] = retry_count + 1
                delay = min(self.base_delay * (2 ** retry_count), self.max_delay)
                logger.warning("消息第 %d 次重试（%ss 后 requeue %s）: %s",
                               retry_count + 1, delay, self.queue, event_id)
                time.sleep(delay)
                channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
            else:
                # 已超限：直接移入 DLQ 并 ack 原消息（不再 nack，避免与 _to_dlq 的 ack 重复结算）
                self._retry_counts.pop(event_id, None)
                self._to_dlq(channel, method, body, reason=f"max-retries({exc})")
            return

        # 处理成功：标记幂等（成功后写入 —— 失败重试必须可再次执行）+ ack
        self._retry_counts.pop(event_id, None)
        if self.idempotency_store:
            self.idempotency_store.mark_processed(event_id)
        channel.basic_ack(delivery_tag=method.delivery_tag)

    def _to_dlq(self, channel, method, body, reason: str, retry_count: int | None = None) -> None:
        """投递死信队列（保留原始消息体 + 失败原因头），并 ack 移除原消息。

        retry_count：DLQ 头 x-retry-count —— 超限死信默认 max_retries；
        直接死信（非法 JSON / 缺 event_id/trace_id）传 0（未经过重试）。
        """
        logger.error("消息进入 DLQ %s（%s）", self.dlq_queue, reason)
        try:
            self._ensure_connection()
            assert self._channel is not None
            self._channel.basic_publish(
                exchange=DEFAULT_EXCHANGE,
                routing_key=self.dlq_queue,
                body=body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False),
                properties=pika.BasicProperties(
                    headers={RETRY_COUNT_HEADER: self.max_retries if retry_count is None else retry_count,
                             "x-dlq-reason": reason}
                ),
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("DLQ 投递失败: %s", exc)
        finally:
            channel.basic_ack(delivery_tag=method.delivery_tag)

    def _close_conn(self) -> None:
        if self._connection and self._connection.is_open:
            try:
                self._connection.close()
            except Exception:  # noqa: BLE001
                pass
        self._connection = None
        self._channel = None

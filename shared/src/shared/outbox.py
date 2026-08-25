"""Outbox 基础组件（可靠事件发布，docs/consistency.md）。

核心不变式：
- 业务数据变化 + outbox_events 必须在**同一个数据库事务**中提交
  （OutboxEventWriter 只做 session.add，不 commit —— 提交由调用方的事务边界完成）。
- OutboxRelay 读取 PENDING 事件发布到 RabbitMQ（publisher confirm），
  发布成功 → SENT；失败 → 指数退避重试，超限 → FAILED（人工介入）。
- 消息必带 event_id（消费幂等键）与 trace_id（链路追踪）。
"""
import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from shared.db import utcnow
from shared.logging_config import logger
from shared.middleware import get_request_id


def new_event_id() -> str:
    return str(uuid.uuid4())


def build_message(
    event_type: str,
    aggregate_type: str,
    aggregate_id: str,
    payload: dict,
    trace_id: str | None = None,
    event_id: str | None = None,
) -> dict:
    """构造标准事件消息：event_id / trace_id 必带（消费幂等 + 链路追踪）。"""
    return {
        "event_id": event_id or new_event_id(),
        "event_type": event_type,
        "aggregate_type": aggregate_type,
        "aggregate_id": str(aggregate_id),
        "trace_id": trace_id or get_request_id() or new_event_id(),
        "payload": payload,
        "occurred_at": utcnow().isoformat(),
    }


class OutboxEventWriter:
    """Outbox 写入器：与业务数据同事务（只 add，不 commit）。"""

    @staticmethod
    def add(
        session: Session,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict,
        trace_id: str | None = None,
        event_id: str | None = None,
    ) -> Any:
        """向当前事务追加一条 outbox 事件（text SQL，不依赖模型注册）。

        注意：本方法不 commit —— 调用方 commit（session_scope / get_db 依赖）时
        业务数据与 outbox_events 原子提交；调用方回滚时两者一起回滚。
        """
        from sqlalchemy import text

        event_id = event_id or new_event_id()
        trace_id = trace_id or get_request_id() or new_event_id()
        session.execute(
            text(
                "INSERT INTO outbox_events "
                "(event_id, aggregate_type, aggregate_id, event_type, payload, trace_id, "
                " status, retry_count, next_retry_at, created_at, updated_at) "
                "VALUES (:event_id, :aggregate_type, :aggregate_id, :event_type, :payload, :trace_id, "
                " 'PENDING', 0, NULL, :now, :now)"
            ),
            {
                "event_id": event_id,
                "aggregate_type": aggregate_type,
                "aggregate_id": str(aggregate_id),
                "event_type": event_type,
                "payload": json.dumps(payload, ensure_ascii=False),
                "trace_id": trace_id,
                "now": utcnow(),
            },
        )
        return event_id


class OutboxRelay:
    """Outbox Relay：扫描 PENDING 事件 → publisher confirm 发布 → 标记 SENT。

    - 批量扫描（FOR UPDATE SKIP LOCKED 防多实例重复发送）
    - 发布失败：retry_count+1，next_retry_at 指数退避（不无限重试）
    - 失败达到 max_retries 次：status=FAILED（保留数据人工排查）
    """

    def __init__(
        self,
        db: Any,
        publisher: Any,
        exchange: str,
        routing_key: str | None = None,
        routing_by_type: dict | None = None,
        batch_size: int = 100,
        max_retries: int = 5,
        base_delay_seconds: int = 2,
        max_delay_seconds: int = 300,
    ) -> None:
        """relay 构造。

        - exchange: 发布目标 exchange；默认 exchange（DEFAULT_EXCHANGE=""）时直连队列
        - routing_key: 显式路由键（直连队列模式必须 = 目标队列名，默认退化为 event_type）
        - routing_by_type: event_type → 目标队列名 映射（同一 outbox 含多种事件类型时
          按类型分队列投递，保证各队列契约纯净，如 order-service 的
          OrderShipped → order.shipped / OrderCreated → order.created）
        """
        self.db = db
        self.publisher = publisher
        self.exchange = exchange
        self.routing_key = routing_key
        self.routing_by_type = routing_by_type or {}
        self.batch_size = batch_size
        self.max_retries = max_retries
        self.base_delay = base_delay_seconds
        self.max_delay = max_delay_seconds

    def _resolve_routing_key(self, event_type: str) -> str:
        """解析事件的路由键：类型映射 > 显式路由键 > 默认退化 event_type。"""
        if event_type in self.routing_by_type:
            return self.routing_by_type[event_type]
        return self.routing_key or event_type

    def pump(self) -> int:
        """执行一轮投递，返回成功发布数。"""
        sent = 0
        with self.db.session_scope() as session:
            # 锁住待发事件（SKIP LOCKED：并发 relay 不重复取）
            rows = session.execute(
                text(
                    "SELECT id, event_id, event_type, aggregate_type, aggregate_id, "
                    "payload, trace_id, status, retry_count, next_retry_at, created_at "
                    "FROM outbox_events "
                    "WHERE status='PENDING' AND (next_retry_at IS NULL OR next_retry_at <= :now) "
                    "ORDER BY id LIMIT :limit FOR UPDATE SKIP LOCKED"
                ),
                {"now": utcnow(), "limit": self.batch_size},
            ).fetchall()
            now = utcnow()
            for row in rows:
                message = {
                    "event_id": row.event_id,
                    "event_type": row.event_type,
                    "aggregate_type": row.aggregate_type,
                    "aggregate_id": row.aggregate_id,
                    "trace_id": row.trace_id,
                    "payload": json.loads(row.payload) if isinstance(row.payload, str) else row.payload,
                    # occurred_at = 事件发生时刻（业务提交时间，同事务落库），非 relay 扫描时刻
                    "occurred_at": row.created_at.isoformat(),
                }
                try:
                    # publisher confirm：broker 确认后返回
                    # 直连队列模式（exchange=""）时 routing_key 必须 = 目标队列名，
                    # 按事件类型映射解析（见 OutboxRelay._resolve_routing_key）
                    self.publisher.publish(self.exchange, self._resolve_routing_key(row.event_type), message)
                except Exception as exc:  # 发布失败：退避重试 / 达到上限 FAILED
                    retry_count = row.retry_count + 1
                    if retry_count >= self.max_retries:
                        session.execute(
                            text("UPDATE outbox_events SET status='FAILED', retry_count=:rc, updated_at=:now "
                                 "WHERE id=:id"),
                            {"rc": retry_count, "now": now, "id": row.id},
                        )
                        logger.error("Outbox 事件投递超限转 FAILED: %s (%s)", row.event_id, exc)
                    else:
                        delay = min(self.base_delay * (2 ** (retry_count - 1)), self.max_delay)
                        session.execute(
                            text("UPDATE outbox_events SET retry_count=:rc, next_retry_at=:nxt, updated_at=:now "
                                 "WHERE id=:id"),
                            {"rc": retry_count, "nxt": now + timedelta(seconds=delay), "now": now, "id": row.id},
                        )
                        logger.warning("Outbox 事件投递失败，第 %d 次重试: %s (%s)", retry_count, row.event_id, exc)
                else:
                    session.execute(
                        text("UPDATE outbox_events SET status='SENT', updated_at=:now WHERE id=:id"),
                        {"now": now, "id": row.id},
                    )
                    sent += 1
        return sent

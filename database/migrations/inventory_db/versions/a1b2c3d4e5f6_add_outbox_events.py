"""add outbox_events to inventory_db

C-8 最终一致性：inventory-service 具备发布事件能力（InventoryReleased）。
结构与 order_db/payment_db/after_sale_db 的 outbox_events 完全一致（含 trace_id）。

Revision ID: a1b2c3d4e5f6
Revises: 7c4d8e9f2a1b3c5d
Create Date: 2026-08-21 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = '7c4d8e9f2a1b3c5d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('outbox_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('event_id', sa.String(length=64), nullable=False, comment='事件 ID（UUID），消费幂等键'),
    sa.Column('aggregate_type', sa.String(length=32), nullable=False, comment='聚合类型，如 inventory'),
    sa.Column('aggregate_id', sa.String(length=64), nullable=False, comment='聚合标识，如订单号'),
    sa.Column('event_type', sa.String(length=64), nullable=False, comment='事件类型，如 InventoryReleased'),
    sa.Column('payload', sa.JSON(), nullable=False, comment='事件体 JSON'),
    sa.Column('trace_id', sa.String(length=64), nullable=False, server_default='', comment='链路追踪 ID（继承请求 request_id）'),
    sa.Column('status', sa.String(length=16), nullable=False, comment='PENDING/SENT/FAILED'),
    sa.Column('retry_count', sa.Integer(), nullable=False),
    sa.Column('next_retry_at', sa.DateTime(), nullable=True, comment='下次重试时间（UTC）'),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('event_id')
    )
    op.create_index('idx_outbox_status_next_retry', 'outbox_events', ['status', 'next_retry_at'], unique=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('idx_outbox_status_next_retry', table_name='outbox_events')
    op.drop_table('outbox_events')
    # ### end Alembic commands ###

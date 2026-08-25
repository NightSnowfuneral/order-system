"""add server_default to outbox_events.trace_id

Revision ID: 888c46789253
Revises: f702dd950084
Create Date: 2026-08-20 17:58:28.303572

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '888c46789253'
down_revision: Union[str, Sequence[str], None] = '638492bed5c0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """DB 层兜底：text SQL / 测试等不传 trace_id 的插入不再报 1364。"""
    op.alter_column("outbox_events", "trace_id", server_default="")


def downgrade() -> None:
    op.alter_column("outbox_events", "trace_id", server_default=None)

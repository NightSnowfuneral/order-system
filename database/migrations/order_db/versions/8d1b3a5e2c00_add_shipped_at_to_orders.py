"""add shipped_at to orders（需求 5.5：发货后记录发货时间）

Revision ID: 8d1b3a5e2c00
Revises: 888c46789253
Create Date: 2026-08-21 06:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8d1b3a5e2c00'
down_revision: Union[str, Sequence[str], None] = '888c46789253'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """orders 增加发货时间列（PENDING_SHIPMENT → SHIPPED 时写入，见状态机）。"""
    op.add_column("orders", sa.Column("shipped_at", sa.DateTime(), nullable=True,
                                      comment="发货时间（UTC）"))


def downgrade() -> None:
    op.drop_column("orders", "shipped_at")

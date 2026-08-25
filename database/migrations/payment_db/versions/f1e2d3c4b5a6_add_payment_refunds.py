"""add payment_refunds table

C-7 售后服务（F09）：退款执行幂等表
- payment_refunds.after_sale_no 唯一：退款幂等键（重复退款请求只执行一次）
- payments.refunded_amount 累计退款金额（防超额退款）

Revision ID: f1e2d3c4b5a6
Revises: 888c46789253
Create Date: 2026-08-21 00:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f1e2d3c4b5a6'
down_revision: Union[str, Sequence[str], None] = '888c46789253'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'payment_refunds',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('payment_no', sa.String(length=64), nullable=False, comment='支付单号（逻辑引用 payments.payment_no）'),
        sa.Column('order_no', sa.String(length=64), nullable=False, comment='订单号'),
        sa.Column('after_sale_no', sa.String(length=64), nullable=False, comment='售后单号（退款幂等键，唯一）'),
        sa.Column('amount', sa.DECIMAL(10, 2), nullable=False, comment='退款金额'),
        sa.Column('status', sa.String(length=16), nullable=False, comment='退款状态（SUCCESS）'),
        sa.Column('refunded_at', sa.DateTime(), nullable=True, comment='退款时间（UTC）'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('after_sale_no', name='uk_payment_refunds_aftersale'),
    )
    op.create_index('idx_payment_refunds_payment', 'payment_refunds', ['payment_no'])
    op.create_index('idx_payment_refunds_order', 'payment_refunds', ['order_no'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('idx_payment_refunds_order', table_name='payment_refunds')
    op.drop_index('idx_payment_refunds_payment', table_name='payment_refunds')
    op.drop_table('payment_refunds')

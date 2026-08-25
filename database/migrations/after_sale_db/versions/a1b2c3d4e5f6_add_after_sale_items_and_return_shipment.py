"""add after_sale_items table and return shipment fields to after_sales

C-7 售后服务（F09）：
- after_sale_items：退货退款按明细（order_item 维度），仅退款整单快照
  （inventory 回补按明细逐 SKU 幂等回补）
- after_sales 增加退货物流字段（return_company / return_tracking_no / return_shipped_at）

Revision ID: a1b2c3d4e5f6
Revises: 888c46789253
Create Date: 2026-08-21 00:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = '888c46789253'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1) after_sales 增加退货物流字段（仅退货退款填写）
    op.add_column('after_sales', sa.Column('return_company', sa.String(length=64), nullable=True, comment='退货物流公司（退货退款填写）'))
    op.add_column('after_sales', sa.Column('return_tracking_no', sa.String(length=64), nullable=True, comment='退货物流单号（退货退款填写）'))
    op.add_column('after_sales', sa.Column('return_shipped_at', sa.DateTime(), nullable=True, comment='退货发出时间（UTC）'))

    # 2) after_sale_items：售后明细（退货退款按明细 / 仅退款整单快照）
    op.create_table(
        'after_sale_items',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('after_sale_id', sa.BigInteger(), nullable=False),
        sa.Column('order_item_no', sa.String(length=64), nullable=False, comment='订单明细号（逻辑引用 order_db.order_items.item_no）'),
        sa.Column('sku_id', sa.BigInteger(), nullable=False, comment='SKU id（逻辑引用 product_db.sku.id）'),
        sa.Column('quantity', sa.Integer(), nullable=False, comment='退货数量'),
        sa.Column('unit_price', sa.DECIMAL(10, 2), nullable=False, comment='单价快照（下单时价格）'),
        sa.Column('refund_amount', sa.DECIMAL(10, 2), nullable=False, comment='该明细退款金额=单价*数量'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['after_sale_id'], ['after_sales.id'], name='fk_aftersale_items_sale'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('after_sale_id', 'order_item_no', name='uk_aftersale_items'),
    )
    op.create_index('idx_aftersale_items_sale', 'after_sale_items', ['after_sale_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('idx_aftersale_items_sale', table_name='after_sale_items')
    op.drop_table('after_sale_items')
    op.drop_column('after_sales', 'return_shipped_at')
    op.drop_column('after_sales', 'return_tracking_no')
    op.drop_column('after_sales', 'return_company')

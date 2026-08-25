"""add merchant scope to inventory tables

数据隔离（docs/data-isolation.md）：
- inventory.merchant_id：商家查询/盘点调整只能操作自己的库存（SKU 归属商家）
- inventory.sku_no：SKU 编号冗余（product_db 逻辑引用，展示/审计用，避免跨库 join）
- inventory_reservation.merchant_id：预占记录归属商家（审计）

Revision ID: 7c4d8e9f2a1b3c5d
Revises: 492ebfb9b8f4
Create Date: 2026-08-21 10:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c4d8e9f2a1b3c5d'
down_revision: Union[str, Sequence[str], None] = '492ebfb9b8f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('inventory', sa.Column(
        'merchant_id', sa.BigInteger(), nullable=False, server_default='0',
        comment='商家 id（数据隔离）'))
    op.add_column('inventory', sa.Column(
        'sku_no', sa.String(length=64), nullable=False, server_default='',
        comment='SKU 编号（冗余展示/审计，逻辑引用 product.sku.sku_no）'))
    op.create_index('idx_inventory_merchant', 'inventory', ['merchant_id'])
    op.add_column('inventory_reservation', sa.Column(
        'merchant_id', sa.BigInteger(), nullable=False, server_default='0',
        comment='商家 id（审计）'))

    # 存量 seed 数据修正（与 product_db seed 对齐：sku 1/2/3 均属商家 1001）
    op.execute("UPDATE inventory SET merchant_id=1001, sku_no='SKU20260820001001' WHERE sku_id=1")
    op.execute("UPDATE inventory SET merchant_id=1001, sku_no='SKU20260820001002' WHERE sku_id=2")
    op.execute("UPDATE inventory SET merchant_id=1001, sku_no='SKU20260820002001' WHERE sku_id=3")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('idx_inventory_merchant', table_name='inventory')
    op.drop_column('inventory_reservation', 'merchant_id')
    op.drop_column('inventory', 'sku_no')
    op.drop_column('inventory', 'merchant_id')

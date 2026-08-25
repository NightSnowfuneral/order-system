"""add stock_released to orders（F08：超时取消库存释放补偿标记）

Revision ID: 9c4d7a1f3b06
Revises: 8d1b3a5e2c00
Create Date: 2026-08-21 07:00:00.000000

背景：超时取消时序为「先迁移后释放」，释放库存失败时订单已 CANCELLED、
不再满足扫描条件。stock_released 标记释放是否已完成：worker 对
CANCELLED 且 stock_released=0 的超时取消单幂等补释放，释放成功置 1，
实现「释放失败可重试、最终一致」（重复执行无重复业务影响）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9c4d7a1f3b06'
down_revision: Union[str, Sequence[str], None] = '8d1b3a5e2c00'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """orders 增加库存释放标记（0=未释放/释放失败，1=已释放，默认 0）。"""
    op.add_column("orders", sa.Column("stock_released", sa.Boolean(), nullable=False,
                                      server_default=sa.text("0"),
                                      comment="取消后库存是否已释放（超时取消补偿标记）"))


def downgrade() -> None:
    op.drop_column("orders", "stock_released")

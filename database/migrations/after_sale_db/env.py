"""Alembic 迁移环境：after_sale_db。

- 迁移文件：database/migrations/after_sale_db/versions/
- 模型来源：services/after-sale-service/app/models（独立 metadata，禁止跨库访问）
- 数据库地址：ini 中的 sqlalchemy.url，可用 DATABASE_URL 环境变量覆盖
"""
import os
import sys
from pathlib import Path

# env.py 位于 <root>/database/migrations/<db>/ 下：parents[3] = 项目根
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services" / "after-sale-service"))
sys.path.insert(0, str(ROOT))

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.models import Base

config = context.config
if os.getenv("DATABASE_URL"):
    config.set_main_option("sqlalchemy.url", os.getenv("DATABASE_URL"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

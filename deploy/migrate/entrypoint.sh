#!/bin/sh
# 数据库初始化：7 schema Alembic 迁移 → seed 测试/初始化数据（幂等，可重复执行）。
# 连接参数全部来自环境变量（compose 注入），不硬编码。
set -e

DB_NAMES="gateway_db product_db inventory_db order_db payment_db logistics_db after_sale_db"
HOST="${MYSQL_HOST:-mysql}"
PORT="${MYSQL_PORT:-3306}"
PASS="${MYSQL_ROOT_PASSWORD:-root123}"

for db in $DB_NAMES; do
  echo "==> alembic upgrade head: $db"
  cd "/workspace/database/migrations/$db" || { echo "迁移目录不存在: $db"; exit 1; }
  DATABASE_URL="mysql+pymysql://root:${PASS}@${HOST}:${PORT}/${db}?charset=utf8mb4" \
    alembic upgrade head
done

echo "==> seed 数据（幂等）"
python /seed.py

echo "==> migrate + seed 完成"

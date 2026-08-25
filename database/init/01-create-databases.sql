-- ============================================================
-- 电商订单履约系统 - 数据库初始化（阶段4）
-- 创建 7 个服务独立 schema（微服务数据库边界，禁止跨库访问）
-- 说明：只建库；建表由 Alembic 迁移执行（database/migrations/）
-- ============================================================

CREATE DATABASE IF NOT EXISTS gateway_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS product_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS inventory_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS order_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS payment_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS logistics_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS after_sale_db
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- 便于集成测试 / 手动排查使用（业务代码始终走各服务账号或 root）
GRANT ALL PRIVILEGES ON gateway_db.*   TO 'root'@'%';
GRANT ALL PRIVILEGES ON product_db.*   TO 'root'@'%';
GRANT ALL PRIVILEGES ON inventory_db.* TO 'root'@'%';
GRANT ALL PRIVILEGES ON order_db.*     TO 'root'@'%';
GRANT ALL PRIVILEGES ON payment_db.*   TO 'root'@'%';
GRANT ALL PRIVILEGES ON logistics_db.* TO 'root'@'%';
GRANT ALL PRIVILEGES ON after_sale_db.* TO 'root'@'%';
FLUSH PRIVILEGES;

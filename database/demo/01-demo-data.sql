-- ============================================================
-- 电商订单履约系统 - Linux 部署演示测试数据（独立文件，不修改 seed）
-- 前置条件：Alembic 迁移已执行（alembic upgrade head）且 seed 已加载
-- 可重复执行（幂等：ON DUPLICATE KEY UPDATE / INSERT IGNORE）
-- 执行方式（Linux）：
--   docker compose exec -T mysql mysql -uroot -proot123 --default-character-set=utf8mb4 \
--     < database/demo/01-demo-data.sql
-- 密码统一 admin123（BCrypt hash 与 seed 一致）；时间统一 UTC_TIMESTAMP()
-- 新增内容：3 个 SPU/4 个 SKU（含库存）、2 个演示用户（buyer003/merchant002）
-- ============================================================

-- ------------------------------------------------------------
-- 1) 演示用户（id 避开 seed：buyer001=1 buyer002=2 merchant001=1001）
-- ------------------------------------------------------------
USE gateway_db;

INSERT INTO users (id, username, password_hash, merchant_id, status, created_at, updated_at) VALUES
  (3,    'buyer003',    '$2b$12$pYgbEreyGWfNXLwuBgETn.zJlCjFtyIHSz4CBVfinwfF.kHg/dKy2', NULL,  'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2001, 'merchant002', '$2b$12$pYgbEreyGWfNXLwuBgETn.zJlCjFtyIHSz4CBVfinwfF.kHg/dKy2', 2001, 'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE merchant_id = VALUES(merchant_id), status = VALUES(status);

INSERT IGNORE INTO user_roles (user_id, role_id, created_at, updated_at) VALUES
  (3, 1, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2001, 2, UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- ------------------------------------------------------------
-- 2) 演示商品（product_db）：3 个 SPU、4 个 SKU
-- ------------------------------------------------------------
USE product_db;

INSERT INTO category (id, name, parent_id, sort, status, created_at, updated_at) VALUES
  (2, '家居日用', NULL, 2, 'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE name = VALUES(name);

INSERT INTO spu (id, spu_no, merchant_id, category_id, name, status, created_at, updated_at) VALUES
  (3, 'SPU202608250003', 1001, 2, '便携充电宝 10000mAh', 'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (4, 'SPU202608250004', 1001, 2, '智能保温杯 500ml',   'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (5, 'SPU202608250005', 2001, 2, '不锈钢餐具套装',     'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE name = VALUES(name), status = VALUES(status);

INSERT INTO sku (id, sku_no, spu_id, name, sale_attrs, price, status, created_at, updated_at) VALUES
  (4, 'SKU20260825000301', 3, '便携充电宝 10000mAh 黑色', '{"color": "黑色", "capacity": "10000mAh"}', 79.00,  'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (5, 'SKU20260825000302', 3, '便携充电宝 10000mAh 白色', '{"color": "白色", "capacity": "10000mAh"}', 79.00,  'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (6, 'SKU20260825000401', 4, '智能保温杯 500ml 哑光灰',  '{"color": "哑光灰", "capacity": "500ml"}',     49.90,  'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (7, 'SKU20260825000501', 5, '不锈钢餐具套装 2 人份',    '{"people": "2人份", "material": "304不锈钢"}',  68.00,  'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE price = VALUES(price), status = VALUES(status);

-- ------------------------------------------------------------
-- 3) 库存（inventory_db）：与上面 4 个 SKU 对应
-- ------------------------------------------------------------
USE inventory_db;

INSERT INTO inventory (sku_id, sku_no, merchant_id, available, locked, sold, version, created_at, updated_at) VALUES
  (4, 'SKU20260825000301', 1001, 200, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (5, 'SKU20260825000302', 1001, 150, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (6, 'SKU20260825000401', 1001, 300, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (7, 'SKU20260825000501', 2001, 100, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE sku_no = VALUES(sku_no), merchant_id = VALUES(merchant_id), available = VALUES(available);

-- 初始化日志（biz_key 唯一，防重复；重复执行不会重复插）
INSERT IGNORE INTO inventory_log (biz_key, sku_id, op_type, quantity, before_available, after_available, before_locked, after_locked, biz_no, operator, remark, created_at, updated_at) VALUES
  ('demo-init-4', 4, 'INIT', 0, 0, 200, 0, 0, 'DEMO', 'system', 'demo 初始化库存', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  ('demo-init-5', 5, 'INIT', 0, 0, 150, 0, 0, 'DEMO', 'system', 'demo 初始化库存', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  ('demo-init-6', 6, 'INIT', 0, 0, 300, 0, 0, 'DEMO', 'system', 'demo 初始化库存', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  ('demo-init-7', 7, 'INIT', 0, 0, 100, 0, 0, 'DEMO', 'system', 'demo 初始化库存', UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- ============================================================
-- 执行完成提示
-- ============================================================
SELECT 'demo-data loaded OK' AS result;

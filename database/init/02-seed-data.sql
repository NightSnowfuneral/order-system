-- ============================================================
-- 电商订单履约系统 - 测试种子数据（阶段4）
-- 前置条件：Alembic 迁移已执行（alembic upgrade head），本脚本可重复执行（幂等）
-- 执行方式：make db-seed  （docker compose exec mysql mysql ... < 本文件）
-- 测试账号密码统一为 admin123（BCrypt 哈希）
-- 时间统一 UTC（UTC_TIMESTAMP()），与业务存储约定一致
-- ============================================================

USE gateway_db;

-- 1) 角色（code 唯一）
INSERT INTO roles (id, code, name, description, created_at, updated_at) VALUES
  (1, 'BUYER',   '买家',   '买家：下单、支付、确认收货、申请售后', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 'MERCHANT','商家',   '商家：商品/库存/订单管理、发货、售后审核', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 'SYSTEM',  '系统',   '系统内部：服务间调用、定时任务、MQ 消费', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE name = VALUES(name);

-- 2) 权限（34 个，code 唯一，编码规范 资源:动作）
INSERT INTO permissions (id, code, name, description, created_at, updated_at) VALUES
  (1,  'product:create',        '创建商品',           '创建 SPU/SKU', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2,  'product:update',        '修改商品',           '修改/上下架 SPU/SKU', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3,  'product:view',          '查看商品',           '商品查询/详情', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (4,  'inventory:view',        '查看库存',           '库存查询', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (5,  'inventory:adjust',      '盘点调整',           '管理员（商家高权限）调整库存', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (6,  'inventory:reserve',     '库存预占',           '内部：下单预占', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (7,  'inventory:release',     '库存释放',           '内部：取消/超时释放', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (8,  'inventory:confirm',     '扣减确认',           '内部：支付成功扣减', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (9,  'order:create',          '创建订单',           '买家下单', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (10, 'order:view_self',       '查询订单',           '买家视角订单查询（只能看自己的订单）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (11, 'order:view_merchant',   '商家查询订单',       '商家视角订单查询', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (12, 'order:cancel',          '超时取消',           '内部：SYSTEM 超时取消订单', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (13, 'order:ship',            '订单发货',           '商家发货', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (14, 'order:confirm',         '自动确认',           '内部：SYSTEM 自动确认收货', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (15, 'payment:create',        '发起支付',           '创建支付单', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (16, 'payment:view_self',     '查询支付',           '买家视角支付状态查询（只能查自己的）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (17, 'payment:callback',      '支付回调',           '内部：支付回调处理（SYSTEM 专属）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (18, 'logistics:create',      '创建物流单',         '内部：发货创建物流单（SYSTEM 专属）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (19, 'logistics:view_self',   '查询物流',           '买家视角物流信息查询（只能查自己的）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (20, 'after_sale:create',     '申请售后',           '买家申请售后', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (21, 'after_sale:audit',      '售后审核',           '商家审核售后申请', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (22, 'after_sale:return_ship','填写退货物流',       '买家填写退货物流单号', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (23, 'after_sale:receive',    '确认收货退款',       '商家确认收到退货并发起退款', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (24, 'after_sale:view_self',  '查询售后',           '买家查询自己的售后单', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (25, 'system:job',            '定时任务',           '超时取消/自动确认收货/退款重试', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (26, 'system:mq',             'MQ 消费',            'Outbox 事件消费', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (27, 'system:sync',           '数据同步',           '数据同步任务', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (28, 'order:cancel_self',      '取消订单',           '买家取消自己的未支付订单', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (29, 'order:confirm_self',     '确认收货',           '买家确认自己的待签收订单', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (30, 'order:view',             '查询订单',           '内部：服务间订单查询（SYSTEM 专属）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (31, 'logistics:sync',         '物流状态同步',       '内部：SYSTEM 物流状态同步（模拟第三方回传）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (32, 'logistics:view',         '查询物流',           '内部：服务间物流查询（SYSTEM 专属）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (33, 'order:refund',           '售后退款订单迁移',   '内部：售后审核通过后订单迁移 REFUNDING（SYSTEM 专属）', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (34, 'payment:refund',         '执行退款',           '内部：售后执行退款（SYSTEM 专属）', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE name = VALUES(name);

-- 售后权限更名（C-7 权限模型：receive / view_self；兼容已建库时 code 回写）
UPDATE permissions SET code='after_sale:receive',   name='确认收货退款' WHERE id=23 AND code='after_sale:confirm_refund';
UPDATE permissions SET code='after_sale:view_self', name='查询售后'     WHERE id=24 AND code='after_sale:view';

-- 3) 角色-权限分配（BUYER 11 / MERCHANT 9 / SYSTEM 15）
INSERT IGNORE INTO role_permissions (role_id, permission_id, created_at, updated_at) VALUES
  -- BUYER
  (1, 3, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 9, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 10, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (1, 28, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 29, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 15, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (1, 16, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 19, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 20, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (1, 22, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (1, 24, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  -- MERCHANT（发货走 order:ship；物流查询/创建为 SYSTEM 内部操作，商家不持物流权限；
  -- 售后查询复用 audit/receive（审核/收货即需可见本商家售后），不持买家视角 view_self）
  (2, 1, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (2, 2, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (2, 3, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 4, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (2, 5, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (2, 11, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 13, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (2, 21, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (2, 23, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  -- SYSTEM
  (3, 6, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 7, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 8, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 12, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 14, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 17, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 18, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 31, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 32, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 25, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 26, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 27, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 30, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 33, UTC_TIMESTAMP(), UTC_TIMESTAMP()), (3, 34, UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- 移除 MERCHANT 的旧 after_sale:view（已更名为买家视角 view_self，商家售后查询由 audit/receive 覆盖）
DELETE FROM role_permissions WHERE role_id=2 AND permission_id=24;

-- 4) 测试账号（密码均为 admin123；merchant001 自身 id=1001，merchant_id=自身，见 docs/role-model.md）
INSERT INTO users (id, username, password_hash, merchant_id, status, created_at, updated_at) VALUES
  (1, 'buyer001',  '$2b$12$pYgbEreyGWfNXLwuBgETn.zJlCjFtyIHSz4CBVfinwfF.kHg/dKy2', NULL,  'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 'buyer002',  '$2b$12$pYgbEreyGWfNXLwuBgETn.zJlCjFtyIHSz4CBVfinwfF.kHg/dKy2', NULL,  'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (1001, 'merchant001', '$2b$12$pYgbEreyGWfNXLwuBgETn.zJlCjFtyIHSz4CBVfinwfF.kHg/dKy2', 1001, 'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE merchant_id = VALUES(merchant_id), status = VALUES(status);

INSERT IGNORE INTO user_roles (user_id, role_id, created_at, updated_at) VALUES
  (1, 1, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 1, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (1001, 2, UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- ============================================================
-- 商品域（product_db）
-- ============================================================
USE product_db;

INSERT INTO category (id, name, parent_id, sort, status, created_at, updated_at) VALUES
  (1, '数码电子', NULL, 1, 'ACTIVE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE name = VALUES(name);

INSERT INTO spu (id, spu_no, merchant_id, category_id, name, status, created_at, updated_at) VALUES
  (1, 'SPU202608200001', 1001, 1, '无线蓝牙耳机 Pro', 'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 'SPU202608200002', 1001, 1, '快充数据线 1.5m', 'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE name = VALUES(name), status = VALUES(status);

INSERT INTO sku (id, sku_no, spu_id, name, sale_attrs, price, status, created_at, updated_at) VALUES
  (1, 'SKU20260820001001', 1, '无线蓝牙耳机 Pro 曜石黑 标准版', '{"color": "曜石黑", "version": "标准版"}', 99.00, 'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 'SKU20260820001002', 1, '无线蓝牙耳机 Pro 珍珠白 Pro版', '{"color": "珍珠白", "version": "Pro版"}', 129.00, 'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 'SKU20260820002001', 2, '快充数据线 1.5m 黑色', '{"length": "1.5m", "color": "黑色"}', 59.90, 'ON_SALE', UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE price = VALUES(price), status = VALUES(status);

-- ============================================================
-- 库存域（inventory_db）
-- ============================================================
USE inventory_db;

-- sku_id 与 product_db.sku.id 对应（跨库逻辑引用，无外键）；merchant_id 与 product_db.spu.merchant_id 对齐
INSERT INTO inventory (sku_id, sku_no, merchant_id, available, locked, sold, version, created_at, updated_at) VALUES
  (1, 'SKU20260820001001', 1001, 100, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 'SKU20260820001002', 1001, 50,  0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (3, 'SKU20260820002001', 1001, 200, 0, 0, 0, UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE sku_no = VALUES(sku_no), merchant_id = VALUES(merchant_id), available = VALUES(available);

-- 初始化日志（biz_key 唯一，防重复）
INSERT IGNORE INTO inventory_log (biz_key, sku_id, op_type, quantity, before_available, after_available, before_locked, after_locked, biz_no, operator, remark, created_at, updated_at)
VALUES ('seed-init', 1, 'INIT', 0, 0, 100, 0, 0, 'SEED', 'system', 'seed 初始化库存', UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- ============================================================
-- 订单域（order_db）：演示订单（用于后续阶段 curl 演示 F01 等）
-- ============================================================
USE order_db;

INSERT INTO orders (id, order_no, client_request_id, user_id, merchant_id, status, total_amount, freight_amount,
                    receiver_name, receiver_phone, receiver_address, expire_at,
                    paid_at, cancelled_at, completed_at, created_at, updated_at) VALUES
  (1, 'SO20260820000001', 'seed-order-001', 1, 1001, 'PENDING_PAYMENT', 357.00, 30.00,
   '张三', '13800000001', '上海市浦东新区测试路 1 号', UTC_TIMESTAMP() + INTERVAL 30 MINUTE,
   NULL, NULL, NULL, UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE status = VALUES(status);

INSERT IGNORE INTO order_items (id, item_no, order_id, sku_id, sku_name, sku_price, quantity, subtotal, created_at, updated_at) VALUES
  (1, 'SO20260820000001-001', 1, 1, '无线蓝牙耳机 Pro 曜石黑', 99.00, 2, 198.00, UTC_TIMESTAMP(), UTC_TIMESTAMP()),
  (2, 'SO20260820000001-002', 1, 2, '无线蓝牙耳机 Pro 珍珠白', 129.00, 1, 129.00, UTC_TIMESTAMP(), UTC_TIMESTAMP());

INSERT IGNORE INTO order_status_logs (id, order_id, from_status, to_status, operator, operator_type, remark, created_at, updated_at) VALUES
  (1, 1, NULL, 'PENDING_PAYMENT', 'buyer001', 'USER', 'seed 下单', UTC_TIMESTAMP(), UTC_TIMESTAMP());

-- ============================================================
-- 支付域（payment_db）：演示支付单
-- ============================================================
USE payment_db;

INSERT INTO payments (id, payment_no, order_no, user_id, method, amount, status, refunded_amount,
                      paid_at, refunded_at, created_at, updated_at) VALUES
  (1, 'PAY20260820000001', 'SO20260820000001', 1, 'wechat', 357.00, 'PENDING', 0.00,
   NULL, NULL, UTC_TIMESTAMP(), UTC_TIMESTAMP())
ON DUPLICATE KEY UPDATE status = VALUES(status);

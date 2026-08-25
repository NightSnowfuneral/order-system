-- ============================================================
-- 电商订单履约系统 - 全量建表语句（SQL DDL，7 库全表）
-- 来源：mysqldump 自实际运行数据库导出（与 Alembic 迁移执行结果一致）
-- 重新初始化顺序：01-create-databases.sql 建库 → 本文件建表 →
--                  02-seed-data.sql（基础数据）→ demo/01-demo-data.sql（演示数据）
-- 执行方式：docker compose exec -T mysql mysql -uroot -proot123 --default-character-set=utf8mb4 < 本文件
-- ============================================================

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS=0;
USE `gateway_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `permissions` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '资源:动作，如 order:create',
  `name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `description` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `code` (`code`)
) ENGINE=InnoDB AUTO_INCREMENT=35 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `role_permissions` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `role_id` bigint NOT NULL,
  `permission_id` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_role_permissions` (`role_id`,`permission_id`),
  KEY `permission_id` (`permission_id`),
  CONSTRAINT `role_permissions_ibfk_1` FOREIGN KEY (`permission_id`) REFERENCES `permissions` (`id`),
  CONSTRAINT `role_permissions_ibfk_2` FOREIGN KEY (`role_id`) REFERENCES `roles` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=72 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `roles` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'BUYER/MERCHANT/SYSTEM',
  `name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `description` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `code` (`code`)
) ENGINE=InnoDB AUTO_INCREMENT=4 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `user_roles` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `user_id` bigint NOT NULL,
  `role_id` bigint NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_user_roles` (`user_id`,`role_id`),
  KEY `role_id` (`role_id`),
  CONSTRAINT `user_roles_ibfk_1` FOREIGN KEY (`role_id`) REFERENCES `roles` (`id`),
  CONSTRAINT `user_roles_ibfk_2` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=9 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `users` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `username` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '登录名，唯一',
  `password_hash` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '密码哈希（BCrypt）',
  `merchant_id` bigint DEFAULT NULL COMMENT '商家账号自身 id（BUYER 为 NULL）',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'ACTIVE/DISABLED',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `username` (`username`)
) ENGINE=InnoDB AUTO_INCREMENT=1004 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

USE `product_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `category` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `parent_id` bigint DEFAULT NULL COMMENT '父分类，NULL 为一级',
  `sort` int NOT NULL COMMENT '排序值',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `parent_id` (`parent_id`),
  CONSTRAINT `category_ibfk_1` FOREIGN KEY (`parent_id`) REFERENCES `category` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `sku` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `sku_no` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'SKU 编号，唯一',
  `spu_id` bigint NOT NULL,
  `name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `sale_attrs` json DEFAULT NULL COMMENT '销售属性，如 {color: 红, size: L}',
  `price` decimal(10,2) NOT NULL COMMENT '售价（分→元，DECIMAL）',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'ON_SALE/OFF_SALE',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `sku_no` (`sku_no`),
  KEY `spu_id` (`spu_id`),
  CONSTRAINT `sku_ibfk_1` FOREIGN KEY (`spu_id`) REFERENCES `spu` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=4 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `spu` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `spu_no` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '商品编号，唯一',
  `merchant_id` bigint NOT NULL COMMENT '商家账号 id（逻辑引用 gateway.users.id）',
  `category_id` bigint NOT NULL,
  `name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'ON_SALE/OFF_SALE',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `spu_no` (`spu_no`),
  KEY `category_id` (`category_id`),
  KEY `idx_spu_merchant_status` (`merchant_id`,`status`),
  CONSTRAINT `spu_ibfk_1` FOREIGN KEY (`category_id`) REFERENCES `category` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

USE `inventory_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `inventory` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `sku_id` bigint NOT NULL COMMENT 'SKU id（逻辑引用 product.sku.id）',
  `available` int NOT NULL COMMENT '可售库存',
  `locked` int NOT NULL COMMENT '锁定库存（已下单未发货）',
  `sold` int NOT NULL COMMENT '已售库存（累计）',
  `version` int NOT NULL COMMENT '乐观锁版本（对账/审计用）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `merchant_id` bigint NOT NULL DEFAULT '0' COMMENT '商家 id（数据隔离）',
  `sku_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT 'SKU 编号（冗余展示/审计，逻辑引用 product.sku.sku_no）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `sku_id` (`sku_id`),
  KEY `idx_inventory_merchant` (`merchant_id`)
) ENGINE=InnoDB AUTO_INCREMENT=10 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `inventory_log` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `sku_id` bigint NOT NULL,
  `biz_key` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '幂等键，如 order_no+sku_id+op',
  `op_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'occupy/release/confirm/refund/adjust',
  `quantity` int NOT NULL COMMENT '变动数量（adjust 可为负）',
  `before_available` int NOT NULL,
  `after_available` int NOT NULL,
  `before_locked` int NOT NULL,
  `after_locked` int NOT NULL,
  `before_sold` int NOT NULL,
  `after_sold` int NOT NULL,
  `biz_no` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '业务单号 order_no/after_sale_no',
  `operator` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `remark` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `biz_key` (`biz_key`),
  KEY `idx_log_biz_no` (`biz_no`),
  KEY `idx_log_sku_created` (`sku_id`,`created_at`)
) ENGINE=InnoDB AUTO_INCREMENT=17 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `inventory_reservation` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `order_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单号',
  `sku_id` bigint NOT NULL,
  `quantity` int NOT NULL COMMENT '预占数量',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'RESERVED/RELEASED/CONFIRMED',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `merchant_id` bigint NOT NULL DEFAULT '0' COMMENT '商家 id（审计）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_reservation_order_sku` (`order_no`,`sku_id`),
  KEY `idx_reservation_sku` (`sku_id`),
  KEY `idx_reservation_status` (`status`)
) ENGINE=InnoDB AUTO_INCREMENT=8 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `outbox_events` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `event_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '事件 ID（UUID），消费幂等键',
  `aggregate_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '聚合类型，如 inventory',
  `aggregate_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '聚合标识，如订单号',
  `event_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '事件类型，如 InventoryReleased',
  `payload` json NOT NULL COMMENT '事件体 JSON',
  `trace_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '链路追踪 ID（继承请求 request_id）',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'PENDING/SENT/FAILED',
  `retry_count` int NOT NULL,
  `next_retry_at` datetime DEFAULT NULL COMMENT '下次重试时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `event_id` (`event_id`),
  KEY `idx_outbox_status_next_retry` (`status`,`next_retry_at`)
) ENGINE=InnoDB AUTO_INCREMENT=4 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

USE `order_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `order_items` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `item_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '明细号，唯一',
  `order_id` bigint NOT NULL,
  `sku_id` bigint NOT NULL COMMENT 'SKU id（逻辑引用 product.sku.id）',
  `sku_name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `sku_price` decimal(10,2) NOT NULL COMMENT '下单时价格快照',
  `quantity` int NOT NULL,
  `subtotal` decimal(10,2) NOT NULL COMMENT '小计=价格*数量',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `item_no` (`item_no`),
  KEY `order_id` (`order_id`),
  KEY `idx_items_sku` (`sku_id`),
  CONSTRAINT `order_items_ibfk_1` FOREIGN KEY (`order_id`) REFERENCES `orders` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=10 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `order_status_logs` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `order_id` bigint NOT NULL,
  `from_status` varchar(32) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '原状态，创建时为 NULL',
  `to_status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `operator` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '操作人（用户 id / SYSTEM）',
  `operator_type` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'USER/MERCHANT/SYSTEM',
  `remark` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_status_log_order_created` (`order_id`,`created_at`),
  KEY `idx_status_log_to` (`to_status`,`created_at`),
  CONSTRAINT `order_status_logs_ibfk_1` FOREIGN KEY (`order_id`) REFERENCES `orders` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=19 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `orders` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `order_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单号，唯一',
  `client_request_id` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '客户端幂等键（创建订单防重）',
  `user_id` bigint NOT NULL COMMENT '买家 id（逻辑引用 gateway.users.id）',
  `merchant_id` bigint NOT NULL COMMENT '商家 id（逻辑引用 gateway.users.id）',
  `status` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单状态机，见 docs/order-flow.md',
  `total_amount` decimal(10,2) NOT NULL COMMENT '订单总额=明细之和+运费',
  `freight_amount` decimal(10,2) NOT NULL COMMENT '运费',
  `receiver_name` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `receiver_phone` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '收货电话（API 层脱敏展示）',
  `receiver_address` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL,
  `expire_at` datetime NOT NULL COMMENT '超时时间（创建+30分钟，UTC）',
  `paid_at` datetime DEFAULT NULL COMMENT '支付时间（UTC）',
  `cancelled_at` datetime DEFAULT NULL COMMENT '取消时间（UTC）',
  `completed_at` datetime DEFAULT NULL COMMENT '完成时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `shipped_at` datetime DEFAULT NULL COMMENT '发货时间（UTC）',
  `stock_released` tinyint(1) NOT NULL DEFAULT '0' COMMENT '取消后库存是否已释放（超时取消补偿标记）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `order_no` (`order_no`),
  UNIQUE KEY `client_request_id` (`client_request_id`),
  KEY `idx_orders_merchant_created` (`merchant_id`,`created_at`),
  KEY `idx_orders_status_created` (`status`,`created_at`),
  KEY `idx_orders_status_expire` (`status`,`expire_at`),
  KEY `idx_orders_user_created` (`user_id`,`created_at`)
) ENGINE=InnoDB AUTO_INCREMENT=10 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `outbox_events` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `event_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '事件 ID（UUID），消费幂等键',
  `aggregate_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '聚合类型，如 order',
  `aggregate_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '聚合标识，如订单号',
  `event_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '事件类型，如 order.inventory_confirmed',
  `payload` json NOT NULL COMMENT '事件体 JSON',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'PENDING/SENT/FAILED',
  `retry_count` int NOT NULL,
  `next_retry_at` datetime DEFAULT NULL COMMENT '下次重试时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `trace_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '链路追踪 ID（继承请求 request_id）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `event_id` (`event_id`),
  KEY `idx_outbox_status_next_retry` (`status`,`next_retry_at`)
) ENGINE=InnoDB AUTO_INCREMENT=15 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

USE `payment_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `outbox_events` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `event_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `aggregate_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `aggregate_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `event_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `payload` json NOT NULL,
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `retry_count` int NOT NULL,
  `next_retry_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `trace_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '链路追踪 ID（继承请求 request_id）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `event_id` (`event_id`),
  KEY `idx_outbox_status_next_retry` (`status`,`next_retry_at`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `payment_callbacks` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `payment_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `callback_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '回调流水 ID（去重键）',
  `signature` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '回调签名',
  `raw_body` text COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '原始回调体',
  `process_status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'SUCCESS/FAILED',
  `remark` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `callback_id` (`callback_id`),
  KEY `idx_callback_payment` (`payment_no`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `payment_refunds` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `payment_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '支付单号（逻辑引用 payments.payment_no）',
  `order_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单号',
  `after_sale_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '售后单号（退款幂等键，唯一）',
  `amount` decimal(10,2) NOT NULL COMMENT '退款金额',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '退款状态（SUCCESS）',
  `refunded_at` datetime DEFAULT NULL COMMENT '退款时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_payment_refunds_aftersale` (`after_sale_no`),
  KEY `idx_payment_refunds_payment` (`payment_no`),
  KEY `idx_payment_refunds_order` (`order_no`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `payments` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `payment_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '支付单号，唯一（回调幂等键）',
  `order_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单号（逻辑引用 order.orders.order_no）',
  `user_id` bigint NOT NULL COMMENT '买家 id（逻辑引用 gateway.users.id）',
  `method` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'wechat/alipay/bankcard',
  `amount` decimal(10,2) NOT NULL COMMENT '支付金额',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'PENDING/SUCCESS/FAILED/REFUNDED',
  `refunded_amount` decimal(10,2) NOT NULL COMMENT '累计退款金额',
  `paid_at` datetime DEFAULT NULL COMMENT '支付时间（UTC）',
  `refunded_at` datetime DEFAULT NULL COMMENT '退款时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `payment_no` (`payment_no`),
  KEY `idx_payments_order_created` (`order_no`,`created_at`),
  KEY `idx_payments_status` (`status`)
) ENGINE=InnoDB AUTO_INCREMENT=7 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

USE `logistics_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `logistics_shipments` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `shipment_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '物流单号（业务），唯一',
  `order_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单号，唯一（一单一物流）',
  `company` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '物流公司',
  `tracking_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '运单号',
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'CREATED/SHIPPED/DELIVERED',
  `shipped_at` datetime DEFAULT NULL COMMENT '发货时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `order_no` (`order_no`),
  UNIQUE KEY `shipment_no` (`shipment_no`),
  KEY `idx_shipment_tracking` (`tracking_no`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

USE `after_sale_db`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `after_sale_items` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `after_sale_id` bigint NOT NULL,
  `order_item_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单明细号（逻辑引用 order_db.order_items.item_no）',
  `sku_id` bigint NOT NULL COMMENT 'SKU id（逻辑引用 product_db.sku.id）',
  `quantity` int NOT NULL COMMENT '退货数量',
  `unit_price` decimal(10,2) NOT NULL COMMENT '单价快照（下单时价格）',
  `refund_amount` decimal(10,2) NOT NULL COMMENT '该明细退款金额=单价*数量',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_aftersale_items` (`after_sale_id`,`order_item_no`),
  KEY `idx_aftersale_items_sale` (`after_sale_id`),
  CONSTRAINT `fk_aftersale_items_sale` FOREIGN KEY (`after_sale_id`) REFERENCES `after_sales` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `after_sale_logs` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `after_sale_id` bigint NOT NULL,
  `from_status` varchar(24) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `to_status` varchar(24) COLLATE utf8mb4_unicode_ci NOT NULL,
  `operator` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `operator_type` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `remark` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_aftersale_log_sale_created` (`after_sale_id`,`created_at`),
  KEY `idx_aftersale_log_to` (`to_status`,`created_at`),
  CONSTRAINT `after_sale_logs_ibfk_1` FOREIGN KEY (`after_sale_id`) REFERENCES `after_sales` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=6 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `after_sales` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `after_sale_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '售后单号（业务），唯一',
  `order_no` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订单号（逻辑引用 order.orders.order_no）',
  `order_item_no` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '明细号（整单售后时为空）',
  `user_id` bigint NOT NULL COMMENT '买家 id（逻辑引用 gateway.users.id）',
  `merchant_id` bigint NOT NULL COMMENT '商家 id（逻辑引用 gateway.users.id）',
  `type` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'RETURN_GOODS/REFUND_ONLY',
  `reason` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '申请原因',
  `refund_amount` decimal(10,2) NOT NULL COMMENT '申请/退款金额',
  `status` varchar(24) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '状态机：PENDING_REVIEW/REVIEW_PASSED/REJECTED/RETURN_SHIPPED/REFUNDING/COMPLETED',
  `refund_payment_no` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '退款支付单号（逻辑引用 payment.payments.payment_no）',
  `rejected_reason` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '驳回原因',
  `completed_at` datetime DEFAULT NULL COMMENT '完成时间（UTC）',
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `return_company` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '退货物流公司（退货退款填写）',
  `return_tracking_no` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '退货物流单号（退货退款填写）',
  `return_shipped_at` datetime DEFAULT NULL COMMENT '退货发出时间（UTC）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `after_sale_no` (`after_sale_no`),
  UNIQUE KEY `uk_aftersale_active` (`order_no`,`type`,`status`),
  KEY `idx_aftersale_merchant_created` (`merchant_id`,`created_at`),
  KEY `idx_aftersale_order` (`order_no`),
  KEY `idx_aftersale_status_created` (`status`,`created_at`),
  KEY `idx_aftersale_user_created` (`user_id`,`created_at`)
) ENGINE=InnoDB AUTO_INCREMENT=4 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `alembic_version` (
  `version_num` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `outbox_events` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `event_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `aggregate_type` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `aggregate_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `event_type` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `payload` json NOT NULL,
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `retry_count` int NOT NULL,
  `next_retry_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `trace_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '链路追踪 ID（继承请求 request_id）',
  PRIMARY KEY (`id`),
  UNIQUE KEY `event_id` (`event_id`),
  KEY `idx_outbox_status_next_retry` (`status`,`next_retry_at`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
SET FOREIGN_KEY_CHECKS=1;

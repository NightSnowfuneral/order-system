# 数据库设计（Database Design）

> 来源：需求文档 + [需求矩阵-requirements-matrix.md](需求矩阵-requirements-matrix.md) + [架构-architecture.md](架构-architecture.md)
> 阶段4产出：ORM 模型（services/*/app/models/）、Alembic 迁移（database/migrations/）、建库/seed 脚本（database/init/）、ER 图（[ER图-er-diagram.md](ER图-er-diagram.md)）
> 阶段18 审计：已与实际 models + Alembic 迁移核对一致；3 处 model/迁移声明差异（A3 索引声明缺失 / A4 inventory outbox model 缺失 / A5 约束命名）见 [假设差异-assumptions.md](假设差异-assumptions.md)。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、总览

| 项 | 约定 |
|---|---|
| MySQL | 8.x（Docker：`mysql:8.0`，宿主机映射 **3307**，见 docker-compose.yml） |
| 字符集 | utf8mb4 / utf8mb4_unicode_ci |
| 引擎 | InnoDB（外键 + 事务 + 行锁） |
| schema | **7 个服务独立 schema**，禁止跨库访问（微服务数据库边界） |
| 主键 | 所有表 `id BIGINT UNSIGNED AUTO_INCREMENT` 代理主键 |
| 业务编号 | 每个业务编号（order_no/sku_id 等）**唯一索引**，兼作幂等键 |
| 金额 | 一律 `DECIMAL(10, 2)`，**禁止 float/double** |
| 时间 | 一律 UTC naive datetime（`shared.db.utcnow`），统一 `created_at`/`updated_at`（NOT NULL） |
| 外键 | **仅库内建外键**；跨库关系一律逻辑引用（不加 FK，见第四节） |

**schema 划分**（与 7 个服务一一对应）：

| schema | 服务 | 表 |
|---|---|---|
| `gateway_db` | gateway | users、roles、permissions、user_roles、role_permissions |
| `product_db` | product-service | category、spu、sku |
| `inventory_db` | inventory-service | inventory、inventory_log、inventory_reservation |
| `order_db` | order-service | orders、order_items、order_status_logs、outbox_events |
| `payment_db` | payment-service | payments、payment_callbacks、payment_refunds、outbox_events |
| `logistics_db` | logistics-service | logistics_shipments |
| `after_sale_db` | after-sale-service | after_sales、after_sale_items、after_sale_logs、outbox_events |

---

## 二、表设计

### 2.1 gateway_db（RBAC，五表模型）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `users` | username、password_hash(BCrypt)、merchant_id(可空)、status | `uk username` | BUYER 与 MERCHANT 同表；MERCHANT 的 merchant_id=自身 id |
| `roles` | code、name、description | `uk code` | BUYER / MERCHANT / SYSTEM |
| `permissions` | code(`资源:动作`)、name、description | `uk code` | 27 个权限，见 [权限模型-permission-model.md](权限模型-permission-model.md) |
| `user_roles` | user_id、role_id | `uk_user_roles(user_id,role_id)`、FK→users/roles | 用户-角色 |
| `role_permissions` | role_id、permission_id | `uk_role_permissions(role_id,permission_id)`、FK→roles/permissions | 角色-权限 |

### 2.2 product_db（商品域）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `category` | name、parent_id(自引用 FK，可空)、sort、status | — | 一级分类（parent_id 预留层级） |
| `spu` | spu_no、merchant_id、category_id(FK)、name、status | `uk spu_no`、`idx_spu_merchant_status(merchant_id,status)` | 商品（merchant_id 逻辑引用 gateway.users.id） |
| `sku` | sku_no、spu_id(FK)、name、sale_attrs(JSON)、price(DECIMAL)、status | `uk sku_no` | 库存量单位；price DECIMAL(10,2) |

### 2.3 inventory_db（库存域，核心一致性）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `inventory` | sku_id、available、locked、sold、version | **`uk sku_id`** | 一 SKU 一行；库存变化只能走条件原子 UPDATE |
| `inventory_log` | biz_key、sku_id、op_type、quantity、before/after_available/locked/sold、biz_no、operator、remark | **`uk biz_key`**、`idx_log_sku_created(sku_id,created_at)`、`idx_log_biz_no(biz_no)` | 全量审计；biz_key=order_no+sku_id+op 防重复入账 |
| `inventory_reservation` | order_no、sku_id、quantity、status | **`uk_reservation_order_sku(order_no,sku_id)`**、`idx_reservation_sku`、`idx_reservation_status` | 预占记录；**唯一约束防重复释放**：释放=状态更新 RELEASED，不允许删行重建 |

### 2.4 order_db（订单域）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `orders` | order_no、client_request_id、user_id、merchant_id、status、total_amount/freight_amount(DECIMAL)、receiver_*、expire_at、paid_at/cancelled_at/completed_at | **`uk order_no`**、**`uk client_request_id`**（创建幂等）、`idx_orders_user_created(user_id,created_at)`、`idx_orders_merchant_created(merchant_id,created_at)`、`idx_orders_status_created(status,created_at)`、`idx_orders_status_expire(status,expire_at)` | 百万级订单查询（用户+时间 / 商家+时间 / 状态+时间 / 超时扫描）；状态机含 PENDING_PAYMENT/PENDING_SHIPMENT/SHIPPED/COMPLETED/CANCELLED，售后链路（F09）新增 **REFUNDING（退款中）、CLOSED（退款完成关闭，终态）** |
| `order_items` | item_no、order_id(FK)、sku_id、sku_name、sku_price/subtotal(DECIMAL)、quantity | `uk item_no`、`idx_items_sku(sku_id)` | 明细；价格快照，不随商品改价变化 |
| `order_status_logs` | order_id(FK)、from_status、to_status、operator、operator_type、remark | `idx_status_log_order_created(order_id,created_at)`、`idx_status_log_to(to_status,created_at)` | 状态机流转日志，每次变更必写 |
| `outbox_events` | event_id、aggregate_type、aggregate_id、event_type、payload(JSON)、trace_id、status、retry_count、next_retry_at、created_at(occurred_at) | **`uk event_id`**、`idx_outbox_status_next_retry(status,next_retry_at)` | 本地消息表：业务同事务写入，relay 发 MQ，消费幂等键=event_id |

### 2.5 payment_db（支付域）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `payments` | payment_no、order_no、user_id、method、amount/refunded_amount(DECIMAL)、status、paid_at/refunded_at | **`uk payment_no`**、`idx_payments_order_created(order_no,created_at)`、`idx_payments_status(status)` | 一单可多次发起支付（失败重试），故 order_no 不唯一；状态含 PENDING/SUCCESS/FAILED/**REFUNDED**（售后退款完成），refunded_amount/refunded_at 由退款链路（F09）同步累计 |
| `payment_refunds` | payment_no、order_no、after_sale_no、amount(DECIMAL)、status、refunded_at | **`uk after_sale_no`**（退款幂等键）、`idx_payment_refunds_payment(payment_no)`、`idx_payment_refunds_order(order_no)` | 退款单（F09）：同步执行退款，仅留 SUCCESS 审计记录；同一售后单重复退款请求 → 唯一约束拦截，返回首笔结果 |
| `payment_callbacks` | payment_no、callback_id、signature、raw_body、process_status、remark | **`uk callback_id`**、`idx_callback_payment(payment_no)` | **回调去重**：callback_id 唯一，重复回调只处理一次 |
| `outbox_events` | 同 order_db | `uk event_id` | 支付成功/退款事件 |

### 2.6 logistics_db（物流域）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `logistics_shipments` | shipment_no、order_no、company、tracking_no、status、shipped_at | **`uk shipment_no`**、**`uk order_no`**（一单一张，发货幂等）、`idx_shipment_tracking(tracking_no)` | 物流单 |

### 2.7 after_sale_db（售后域）

| 表 | 关键列 | 唯一/索引 | 说明 |
|---|---|---|---|
| `after_sales` | after_sale_no、order_no、order_item_no(整单售后为空，明细见 after_sale_items)、user_id、merchant_id、type、reason、refund_amount(DECIMAL)、status、refund_payment_no、rejected_reason、completed_at、return_company、return_tracking_no、return_shipped_at | **`uk after_sale_no`**、**`uk_aftersale_active(order_no,type,status)`**（同单同类型最多一条进行中，防重复申请/退款）、`idx_aftersale_user_created(user_id,created_at)`、`idx_aftersale_merchant_created(merchant_id,created_at)`、`idx_aftersale_order(order_no)`、`idx_aftersale_status_created(status,created_at)` | 售后单：type=REFUND_ONLY（仅退款）/RETURN_REFUND（退货退款）；status=PENDING_REVIEW/REVIEW_PASSED/REVIEW_REJECTED/RETURN_SHIPPED/REFUNDING/COMPLETED；return_* 退货物流字段仅退货退款填写 |
| `after_sale_items` | after_sale_id(FK)、order_item_no、sku_id、quantity、unit_price/refund_amount(DECIMAL) | **`uk_aftersale_items(after_sale_id,order_item_no)`**、`idx_aftersale_items_sale(after_sale_id)` | 售后明细：退货退款按 order_item 维度；仅退款为整单快照（库存回补按明细逐 SKU 幂等） |
| `after_sale_logs` | after_sale_id(FK)、from_status、to_status、operator、operator_type、remark | `idx_aftersale_log_sale_created(after_sale_id,created_at)`、`idx_aftersale_log_to(to_status,created_at)` | 售后状态日志，每次状态变更必写 |
| `outbox_events` | 同 order_db | `uk event_id` | 退款事件 |

---

## 三、幂等约束汇总（数据库层兜底）

> 应用层先做状态机守卫 + 幂等键判断，数据库唯一约束作为**最终兜底**（并发/重复请求穿透时拦截）。

| 幂等场景 | 数据库保障 |
|---|---|
| 创建订单重复提交 | `orders.client_request_id` 唯一 |
| 库存预占/释放/确认/回补重复 | `inventory_log.biz_key` 唯一（order_no+sku_id+op；退货退款回补=after_sale_no+sku_id+refund）+ 条件原子 UPDATE |
| 重复释放库存 | `inventory_reservation.uk_reservation_order_sku`（order_no+sku_id 唯一，释放=更新状态） |
| 支付回调重复 | `payment_callbacks.callback_id` 唯一 + `payments.payment_no` 唯一 |
| 售后重复退款 | `payment_refunds.after_sale_no` 唯一（退款幂等）+ `after_sales.uk_aftersale_active(order_no,type,status)`（防重复申请） |
| MQ 重复投递 | `outbox_events.event_id` 唯一（发布幂等）+ 消费端 Redis 幂等（`<service>:consumed:{event_id}`，RabbitMQConsumer + RedisIdempotencyStore） |
| 超时取消/自动确认重复执行 | 订单状态机守卫（PENDING_PAYMENT→CANCELLED 单向）+ 状态日志 |

---

## 四、跨库引用（逻辑引用，禁止跨库外键）

| 逻辑引用 | 说明 |
|---|---|
| `orders.user_id` / `payments.user_id` / `after_sales.user_id` → `gateway_db.users.id` | 买家 |
| `orders.merchant_id` / `spu.merchant_id` / `after_sales.merchant_id` → `gateway_db.users.id` | 商家账号 id |
| `inventory.sku_id` / `order_items.sku_id` / `after_sale_items.sku_id` → `product_db.sku.id` | SKU |
| `payments.order_no` / `logistics_shipments.order_no` / `after_sales.order_no` / `payment_refunds.order_no` → `order_db.orders.order_no` | 订单（业务编号） |
| `after_sales.refund_payment_no` / `payment_refunds.payment_no` → `payment_db.payments.payment_no` | 原支付单 |
| `after_sale_items.order_item_no` → `order_db.order_items.item_no` | 订单明细号 |
| `inventory_reservation.order_no` → `order_db.orders.order_no` | 预占归属 |

**原因**：微服务各库独立部署/迁移，跨库外键会耦合 schema 变更并破坏服务边界；一致性由服务编排（REST + MQ Outbox）保证，见 [一致性-consistency.md](一致性-consistency.md)。

---

## 五、迁移与初始化流程

```bash
# 1. 启动 MySQL（宿主机 3307，首次启动自动执行 01-create-databases.sql 建库）
make db-up

# 2. 执行 7 个 schema 的 Alembic 迁移（database/migrations/<db>/）
make db-migrate

# 3. 写入 seed 测试数据（幂等，可重复执行）
make db-seed

# 4. 数据库集成测试（表/索引/唯一约束/外键/幂等）
make db-test
```

- 迁移环境：每库独立 `database/migrations/<db>/`（alembic.ini + env.py + versions/），env.py 从对应服务 `app.models` 导入 `Base.metadata`。
- 数据库地址：alembic.ini 默认 `mysql+pymysql://root:root123@127.0.0.1:3307/<db>?charset=utf8mb4`，可用 `DATABASE_URL` 环境变量覆盖。
- 新改模型后生成迁移：`make db-revision m="变更描述"`（autogenerate），审核后 `make db-migrate`。
- **禁止使用 `Base.metadata.create_all()` 代替 Alembic**（迁移即版本管理）。

### 全量建表语句（database/init/00-create-tables.sql）

Alembic 迁移是**版本管理主路径**（改模型必须走迁移）；`00-create-tables.sql` 提供等价的纯 SQL 全量 DDL（`mysqldump --no-data` 自实际运行数据库导出，与 Alembic 执行结果一致），用于手工初始化、交付物查阅、无 Python 环境建表：

- 内容：7 个 schema 全部 32 张表（25 张业务表 + 7 张 `alembic_version`），含主键/唯一键/索引/外键/`COMMENT`/`utf8mb4_unicode_ci` 字符集。
- 头尾含 `SET FOREIGN_KEY_CHECKS=0/1`（mysqldump 按字母序导出表，外键表可能先于被引用表出现，全新建库时需关闭外键检查）。
- 执行方式（Linux 上等效）：
  ```bash
  docker compose exec -T mysql mysql -uroot -proot123 --default-character-set=utf8mb4 \
    < database/init/00-create-tables.sql
  ```
- 完整初始化顺序：`01-create-databases.sql`（建库）→ `00-create-tables.sql`（建表）→ `02-seed-data.sql`（基础测试数据）→ `database/demo/01-demo-data.sql`（演示数据）。
- 已验证：临时 7 库实测执行，32 张表全部创建成功（2026-08-25）。

### seed 数据（database/init/02-seed-data.sql）

| 数据 | 内容 |
|---|---|
| RBAC | 3 角色（BUYER/MERCHANT/SYSTEM）+ 27 权限 + 31 条角色-权限分配 |
| 账号 | buyer001 / buyer002（BUYER）、merchant001（MERCHANT，id=1001，merchant_id=1001），密码均 `admin123` |
| 商品 | 1 分类（数码电子）、2 SPU、3 SKU（价格 99.00 / 129.00 / 59.90） |
| 库存 | sku 1/2/3 可售 100 / 50 / 200 + 1 条 INIT 日志 |
| 演示订单 | SO20260820000001（PENDING_PAYMENT，2 明细，总额 357.00）+ 1 条 PENDING 支付单 PAY20260820000001 |

### 演示数据（database/demo/01-demo-data.sql）

独立于 seed 的演示数据（幂等，`ON DUPLICATE KEY UPDATE` / `INSERT IGNORE`，可重复执行），供 Linux 部署后走通"下单→支付→发货→确认→售后"完整流程：

| 数据 | 内容 |
|---|---|
| 账号 | buyer003（BUYER，id=3）、merchant002（MERCHANT，id=2001，merchant_id=2001），密码均 `admin123` |
| 商品 | 1 分类（家居日用）+ 3 SPU + 4 SKU（充电宝 ¥79.00×2 款、保温杯 ¥49.90、餐具套装 ¥68.00） |
| 库存 | sku 4-7 可售 200/150/300/100 + 4 条 INIT 日志（biz_key `demo-init-4~7` 防重复） |

配套演示 token 与 Postman 文件见 [部署-deployment.md](部署-deployment.md)（Linux 演示包）。

---

## 六、数据库边界与安全

1. **服务只能访问自己的 schema**：连接串/账号按服务隔离，代码层不出现跨库表名。
2. 金额计算在应用层用 `Decimal`（SQLAlchemy DECIMAL 返回），禁用 float 四舍五入。
3. 库存一致性以 MySQL 为最终数据源：Redis 仅只读缓存/锁，不作一致性依据（[库存流程-inventory-flow.md](库存流程-inventory-flow.md)）。
4. 时间统一 UTC：入库用 `utcnow()`（naive UTC），展示层再转本地时区。

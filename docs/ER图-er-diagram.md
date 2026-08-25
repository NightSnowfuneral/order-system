# ER 图（Entity-Relationship Diagram）

> 阶段4产出，与 [数据库-database.md](数据库-database.md) 配套。实线 = 库内外键；跨库关系为**逻辑引用**（虚线概念，无物理外键），图中以说明文字标注。
> 阶段18 审计：已与实际 models 核对一致（表/字段/外键相符；3 处 model/迁移声明差异见 [假设差异-assumptions.md](假设差异-assumptions.md)）。
> 渲染：GitHub / VS Code（Markdown Preview Mermaid Support）直接预览。

---

## 一、总览：7 个 schema 与跨库逻辑引用

```
gateway_db        product_db         inventory_db
┌─────────────┐   ┌──────────────┐   ┌──────────────────┐
│ users        │   │ category     │   │ inventory        │
│ roles        │   │ spu          │   │ inventory_log    │
│ permissions  │   │ sku          │   │ inventory_reservation
│ user_roles   │   └──────┬───────┘   └──────────────────┘
│ role_permissions     逻辑引用        ▲ 逻辑引用
└──────┬──────┘   │  (merchant_id)    │ (sku_id)
       │ 逻辑引用  │                   │
       ▼           ▼                   │
order_db ───────┐  └───────────────────┘
┌──────────────────────┐        ┌──────────────────┐
│ orders  ◄──────┬─────┤ 逻辑   │ payments         │
│ order_items    │     │ 引用   │ payment_callbacks│
│ order_status_logs│    │ (order_no)              │
│ outbox_events  │     │        │ payment_refunds  │
└────────┬─────────────┘        └──────────────────┘
         │ 逻辑引用 (order_no / after_sale_no 退款)
         ▼
┌──────────────────┐   ┌──────────────────┐
│ logistics_shipments│  │ after_sales      │
│ (logistics_db)    │   │ after_sale_items │
└──────────────────┘   │ after_sale_logs  │
                       │ outbox_events    │
                       └──────────────────┘
```

**跨库逻辑引用清单**（详见 [数据库-database.md 第四节](数据库-database.md#四跨库引用逻辑引用禁止跨库外键)）：

| 引用 | 说明 |
|---|---|
| `orders/payments/after_sales.user_id` → `users.id` | 买家 |
| `orders/spu/after_sales.merchant_id` → `users.id` | 商家 |
| `inventory.sku_id`、`order_items.sku_id`、`after_sale_items.sku_id` → `sku.id` | SKU |
| `payments.order_no`、`logistics_shipments.order_no`、`after_sales.order_no`、`payment_refunds.order_no` → `orders.order_no` | 订单号 |
| `after_sales.refund_payment_no`、`payment_refunds.payment_no` → `payments.payment_no` | 原支付单 |
| `after_sale_items.order_item_no` → `order_items.item_no` | 订单明细号 |

---

## 二、gateway_db（RBAC 五表）

```mermaid
erDiagram
    USERS ||--o{ USER_ROLES : "拥有"
    ROLES ||--o{ USER_ROLES : "被分配"
    ROLES ||--o{ ROLE_PERMISSIONS : "包含"
    PERMISSIONS ||--o{ ROLE_PERMISSIONS : "被包含"

    USERS {
        bigint id PK
        string username UK "登录名"
        string password_hash "BCrypt"
        bigint merchant_id "商家=自身id,买家NULL"
        string status "ACTIVE/DISABLED"
        datetime created_at "UTC"
        datetime updated_at "UTC"
    }
    ROLES {
        bigint id PK
        string code UK "BUYER/MERCHANT/SYSTEM"
        string name
        string description
        datetime created_at
        datetime updated_at
    }
    PERMISSIONS {
        bigint id PK
        string code UK "资源:动作, 27个"
        string name
        string description
        datetime created_at
        datetime updated_at
    }
    USER_ROLES {
        bigint id PK
        bigint user_id FK
        bigint role_id FK
        datetime created_at
        datetime updated_at
        "UK(user_id, role_id)"
    }
    ROLE_PERMISSIONS {
        bigint id PK
        bigint role_id FK
        bigint permission_id FK
        datetime created_at
        datetime updated_at
        "UK(role_id, permission_id)"
    }
```

---

## 三、product_db（商品域）

```mermaid
erDiagram
    CATEGORY ||--o{ SPU : "分类"
    SPU ||--o{ SKU : "包含"
    CATEGORY ||--o{ CATEGORY : "parent_id 自引用(可空)"

    CATEGORY {
        bigint id PK
        string name
        bigint parent_id FK "父分类, NULL一级"
        int sort
        string status "ACTIVE"
        datetime created_at
        datetime updated_at
    }
    SPU {
        bigint id PK
        string spu_no UK "商品编号"
        bigint merchant_id "逻辑引用 users.id"
        bigint category_id FK
        string name
        string status "ON_SALE/OFF_SALE"
        datetime created_at
        datetime updated_at
        "IDX(merchant_id, status)"
    }
    SKU {
        bigint id PK
        string sku_no UK "SKU编号"
        bigint spu_id FK
        string name
        json sale_attrs "销售属性"
        decimal price "DECIMAL(10,2)"
        string status "ON_SALE/OFF_SALE"
        datetime created_at
        datetime updated_at
    }
```

---

## 四、inventory_db（库存域，核心一致性）

```mermaid
erDiagram
    INVENTORY ||--o{ INVENTORY_LOG : "变更审计"
    INVENTORY ||--o{ INVENTORY_RESERVATION : "预占记录"
    INVENTORY {
        bigint id PK
        bigint sku_id UK "逻辑引用 product.sku.id"
        int available "可售"
        int locked "锁定"
        int sold "已售"
        int version "乐观锁"
        datetime created_at
        datetime updated_at
    }
    INVENTORY_LOG {
        bigint id PK
        string biz_key UK "幂等: order_no+sku_id+op"
        bigint sku_id
        string op_type "occupy/release/confirm/refund/adjust"
        int quantity
        int before_available
        int after_available
        int before_locked
        int after_locked
        int before_sold
        int after_sold
        string biz_no "业务单号"
        string operator
        string remark
        datetime created_at
        datetime updated_at
        "IDX(sku_id, created_at) / IDX(biz_no)"
    }
    INVENTORY_RESERVATION {
        bigint id PK
        string order_no "逻辑引用 orders.order_no"
        bigint sku_id
        int quantity
        string status "RESERVED/RELEASED/CONFIRMED"
        datetime created_at
        datetime updated_at
        "UK(order_no, sku_id) 防重复释放"
        "IDX(sku_id) / IDX(status)"
    }
```

---

## 五、order_db（订单域）

```mermaid
erDiagram
    ORDERS ||--o{ ORDER_ITEMS : "明细"
    ORDERS ||--o{ ORDER_STATUS_LOGS : "状态流转"
    ORDERS ||--o{ OUTBOX_EVENTS : "事件(同事务)"

    ORDERS {
        bigint id PK
        string order_no UK "订单号"
        string client_request_id UK "创建幂等键"
        bigint user_id "逻辑引用 users.id"
        bigint merchant_id "逻辑引用 users.id"
        string status "状态机(售后新增 REFUNDING/CLOSED)"
        decimal total_amount "DECIMAL(10,2)"
        decimal freight_amount "DECIMAL(10,2)"
        string receiver_name
        string receiver_phone
        string receiver_address
        datetime expire_at "超时时间 UTC"
        datetime paid_at
        datetime cancelled_at
        datetime completed_at
        datetime created_at
        datetime updated_at
        "IDX(user_id, created_at) 买家查询"
        "IDX(merchant_id, created_at) 商家查询"
        "IDX(status, created_at) 状态筛选"
        "IDX(status, expire_at) 超时扫描"
    }
    ORDER_ITEMS {
        bigint id PK
        string item_no UK "明细号"
        bigint order_id FK
        bigint sku_id "逻辑引用 product.sku.id"
        string sku_name "快照"
        decimal sku_price "快照 DECIMAL(10,2)"
        int quantity
        decimal subtotal "DECIMAL(10,2)"
        datetime created_at
        datetime updated_at
        "IDX(sku_id)"
    }
    ORDER_STATUS_LOGS {
        bigint id PK
        bigint order_id FK
        string from_status "NULL=创建"
        string to_status
        string operator
        string operator_type "USER/MERCHANT/SYSTEM"
        string remark
        datetime created_at
        datetime updated_at
        "IDX(order_id, created_at)"
        "IDX(to_status, created_at)"
    }
    OUTBOX_EVENTS {
        bigint id PK
        string event_id UK "MQ消费幂等键"
        string aggregate_type
        string aggregate_id
        string event_type
        json payload
        string status "PENDING/SENT/FAILED"
        int retry_count
        datetime next_retry_at
        datetime created_at
        datetime updated_at
        "IDX(status, next_retry_at)"
    }
```

---

## 六、payment_db（支付域）

```mermaid
erDiagram
    PAYMENTS ||--o{ PAYMENT_CALLBACKS : "回调记录"
    PAYMENTS ||--o{ PAYMENT_REFUNDS : "退款单(F09)"

    PAYMENTS {
        bigint id PK
        string payment_no UK "支付单号,回调幂等键"
        string order_no "逻辑引用 orders.order_no"
        bigint user_id "逻辑引用 users.id"
        string method "wechat/alipay/bankcard"
        decimal amount "DECIMAL(10,2)"
        string status "PENDING/SUCCESS/FAILED/REFUNDED"
        decimal refunded_amount "DECIMAL(10,2)"
        datetime paid_at
        datetime refunded_at
        datetime created_at
        datetime updated_at
        "IDX(order_no, created_at) 一单多支付"
        "IDX(status)"
    }
    PAYMENT_REFUNDS {
        bigint id PK
        string payment_no "逻辑引用 payments.payment_no"
        string order_no "逻辑引用 orders.order_no"
        string after_sale_no UK "退款幂等键"
        decimal amount "DECIMAL(10,2)"
        string status "SUCCESS"
        datetime refunded_at
        datetime created_at
        datetime updated_at
        "IDX(payment_no)"
        "IDX(order_no)"
    }
    PAYMENT_CALLBACKS {
        bigint id PK
        string payment_no
        string callback_id UK "回调去重键"
        string signature
        text raw_body "原始回调"
        string process_status "SUCCESS/FAILED"
        string remark
        datetime created_at
        datetime updated_at
        "IDX(payment_no)"
    }
    OUTBOX_EVENTS {
        bigint id PK
        string event_id UK
        string aggregate_type
        string aggregate_id
        string event_type
        json payload
        string status
        int retry_count
        datetime next_retry_at
        datetime created_at
        datetime updated_at
        "IDX(status, next_retry_at)"
    }
```

---

## 七、logistics_db（物流域）

```mermaid
erDiagram
    LOGISTICS_SHIPMENTS {
        bigint id PK
        string shipment_no UK "物流单号"
        string order_no UK "订单号,一单一张"
        string company "物流公司"
        string tracking_no "运单号"
        string status "CREATED/SHIPPED/DELIVERED"
        datetime shipped_at
        datetime created_at
        datetime updated_at
        "IDX(tracking_no)"
    }
```

---

## 八、after_sale_db（售后域）

```mermaid
erDiagram
    AFTER_SALES ||--o{ AFTER_SALE_ITEMS : "明细(库存回补维度)"
    AFTER_SALES ||--o{ AFTER_SALE_LOGS : "状态流转"
    AFTER_SALES ||--o{ OUTBOX_EVENTS : "事件(同事务)"

    AFTER_SALES {
        bigint id PK
        string after_sale_no UK "售后单号"
        string order_no "逻辑引用 orders.order_no"
        string order_item_no "整单售后为NULL"
        bigint user_id "逻辑引用 users.id"
        bigint merchant_id "逻辑引用 users.id"
        string type "REFUND_ONLY/RETURN_REFUND"
        string reason
        decimal refund_amount "DECIMAL(10,2)"
        string status "PENDING_REVIEW/REVIEW_PASSED/REVIEW_REJECTED/RETURN_SHIPPED/REFUNDING/COMPLETED"
        string refund_payment_no "逻辑引用 payments.payment_no"
        string rejected_reason
        datetime completed_at
        string return_company "退货物流公司(退货退款)"
        string return_tracking_no "退货运单号(退货退款)"
        datetime return_shipped_at "退货发出时间"
        datetime created_at
        datetime updated_at
        "UK(order_no, type, status) 防重复申请/退款"
        "IDX(user_id, created_at)"
        "IDX(merchant_id, created_at)"
        "IDX(order_no)"
        "IDX(status, created_at)"
    }
    AFTER_SALE_ITEMS {
        bigint id PK
        bigint after_sale_id FK
        string order_item_no "逻辑引用 order_items.item_no"
        bigint sku_id "逻辑引用 product.sku.id"
        int quantity "退货数量"
        decimal unit_price "单价快照"
        decimal refund_amount "DECIMAL(10,2)"
        datetime created_at
        datetime updated_at
        "UK(after_sale_id, order_item_no)"
        "IDX(after_sale_id)"
    }
    AFTER_SALE_LOGS {
        bigint id PK
        bigint after_sale_id FK
        string from_status
        string to_status
        string operator
        string operator_type
        string remark
        datetime created_at
        datetime updated_at
        "IDX(after_sale_id, created_at)"
        "IDX(to_status, created_at)"
    }
    OUTBOX_EVENTS {
        bigint id PK
        string event_id UK
        string aggregate_type
        string aggregate_id
        string event_type
        json payload
        string status
        int retry_count
        datetime next_retry_at
        datetime created_at
        datetime updated_at
        "IDX(status, next_retry_at)"
    }
```

---

## 九、关键设计点回顾

1. **百万级订单查询**：`orders` 四个组合索引覆盖「用户+时间」「商家+时间」「状态+时间」「状态+超时时间」，避免全表扫描与 filesort。
2. **并发防超卖**：`inventory` 单行 + 条件原子 UPDATE（`available >= quantity`），`inventory_reservation` 唯一约束兜底重复预占/释放。
3. **幂等兜底**：全部业务编号唯一（order_no / payment_no / after_sale_no / shipment_no / callback_id / event_id / biz_key / client_request_id / sku_id）；售后退款另以 `payment_refunds.after_sale_no` 唯一兜底，库存回补以 `inventory_log.biz_key`（after_sale_no+sku_id+refund）唯一兜底。
4. **金额**：所有金额列 `DECIMAL(10,2)`；**禁止 float**。
5. **时间**：全部 `created_at` / `updated_at`，UTC naive（`utcnow()`），禁止 MySQL `CURRENT_TIMESTAMP` 本地时区混用（seed 脚本用 `UTC_TIMESTAMP()`）。
6. **外键**：库内父子关系（明细→订单、日志→单据、关联→主表）全部物理外键；跨库仅逻辑引用。

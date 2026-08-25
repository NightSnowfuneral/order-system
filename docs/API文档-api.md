# API 文档（与实际 OpenAPI 一致）

> 阶段18 审计：本文档逐条核对各服务 `app/api/` 下实际路由代码与 `app/schemas/` 下实际 Pydantic 模型（请求/响应字段），与实际 OpenAPI（`/openapi.json` / `/docs`）一致。内部端点仅列出实际存在的路径；未实现的接口一律不列。请求/响应示例均为真实可跑通的格式（见 11 节）。

## 1. 通用约定

- **统一前缀**：业务端点 `/api/v1/...`；内部端点 `/api/v1/internal/...`。
- **认证**：`Authorization: Bearer <JWT>`（HS256，`JWT_SECRET` 签名；payload：`user_id`/`username`/`roles`/`permissions`/`merchant_id`/`token_type`）。无注册/登录接口，token 由服务端签发。
- **鉴权依赖**：`require_permission(permission, roles=None)`（单权限，`roles` 为可选角色收窄，如 `roles=["SYSTEM"]`）；`require_any_permission(*permissions)`（任一权限即可；为 order/payment/after-sale 三服务各自 `api/deps.py` 中的实现）。
- **角色**：`BUYER` / `MERCHANT` / `SYSTEM`。
- **统一响应结构**：业务成功 `{"code": 0, "message": "ok", "data": {...}}`；失败 `{"code": <业务码>, "message": <原因>}`。HTTP 状态：200 成功；403 权限不足；404 不存在/不可见（越权不区分 403/404，避免枚举）；40910 库存不足（F02/F03 实际观察）；50300 网关下游不可达（Gateway 转发失败时实际响应码）。
- **金额约定**：请求金额字段用 `Decimal` 校验（禁止 float 精度丢失）；响应金额统一序列化为**字符串**（如 `"99.00"`）。请求体传金额同样建议用字符串（如 `"158.00"`）。
- **时间约定**：一律 UTC 落库；响应中的时间字段为 UTC ISO 格式。
- **请求 ID**：Gateway 中间件透传 `x-request-id`（透传白名单含 `authorization`/`content-type`/`x-request-id`/`user-agent`）。
- **唯一对外入口**：Gateway `http://localhost:8000`。各服务直连端口（8001-8006）仅供容器内部网络互访与测试；Gateway 拦截 `/api/v1/internal/*`（404 `{"code":40400,"message":"not found"}`），内部端点不对外暴露。

## 2. Gateway（:8000）

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/health` | 无 | 健康检查 |
| 任意 | `/api/v1/{path:path}` | 无（透传） | 反向代理：products/categories → product-service:8001；inventory → :8002；orders → :8003；payments → :8004；logistics → :8005；after-sales → :8006 |
| 任意 | `/api/v1/internal/*` | — | **拦截 404**（不对外暴露） |

> 网关透传 `authorization`/`content-type` 等头，业务鉴权在各服务执行；请求/响应体原样透传。外部调用**只走网关 8000**，路径与各服务直连一致。

## 3. Product Service（:8001）

### 3.1 端点表

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| POST | `/api/v1/products/spu` | `product:create` | — |
| POST | `/api/v1/products/spu/{spu_id}/publish` | `product:update` | — |
| POST | `/api/v1/products/spu/{spu_id}/unpublish` | `product:update` | — |
| GET | `/api/v1/products` | `product:view` | — |
| GET | `/api/v1/products/{spu_id}` | `product:view` | — |
| GET | `/api/v1/categories` | `product:view` | — |
| GET | `/api/v1/internal/skus/{sku_id}` | `product:view` | **SYSTEM** |

### 3.2 请求/响应

**POST `/api/v1/products/spu`**（创建 SPU + SKU，商家）

请求体 `SpuCreate`：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| name | string | ✅ | 商品名称（1-128） |
| category_id | int | ✅ | 分类 id（>0） |
| skus | array | ✅ | SKU 列表（1-100 个），销售属性组合须唯一 |
| spu_no | string | ❌ | SPU 编号（缺省自动生成） |

`skus[]` 元素 `SkuCreate`：`name`（必填，1-128）、`sale_attrs`（可选，如 `{"color":"黑色"}`）、`price`（必填，Decimal>0，如 `"99.00"`）、`sku_no`（可选，缺省自动生成）。

响应 `data`（`SpuDetailOut`）：`id`、`spu_no`、`merchant_id`、`category_id`、`name`、`status`（ON_SALE/OFF_SALE）、`skus[]`（每项含 `id`/`sku_no`/`spu_id`/`name`/`sale_attrs`/`price`(字符串)/`status`）。

**POST `/api/v1/products/spu/{spu_id}/publish` / `/unpublish`**（上架/下架，商家）

无请求体。响应 `data`：`SpuDetailOut`（同创建，`status` 已变化）。

**GET `/api/v1/products`**（商品分页查询）

Query 参数：`keyword`（商品名模糊，可选）、`category_id`（可选）、`status`（可选；买家视角强制在售）、`page`（默认 1）、`page_size`（默认 20，≤100）。

响应 `data`（`ProductPageOut`）：`items[]`（`SpuOut`：`id`/`spu_no`/`merchant_id`/`category_id`/`name`/`status`）、`total`、`page`、`page_size`。

**GET `/api/v1/products/{spu_id}`**（商品详情）

响应 `data`：`SpuDetailOut`（SPU + `skus[]`）。

**GET `/api/v1/categories`**：响应 `data` 为分类数组（`id`/`name`/`parent_id`/`sort`/`status`）。

**GET `/api/v1/internal/skus/{sku_id}`**（内部，SYSTEM）：响应 `data`（`SkuInternalOut`）：`sku_id`/`sku_no`/`sku_name`/`sku_price`(字符串)/`sku_status`。

## 4. Inventory Service（:8002）

### 4.1 端点表

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| GET | `/api/v1/inventory` | `inventory:view` | — |
| GET | `/api/v1/inventory/logs` | `inventory:view` | — |
| POST | `/api/v1/inventory/{sku_id}/adjust` | `inventory:adjust` | — |
| POST | `/api/v1/internal/inventory/{sku_id}/occupy` | `inventory:reserve` | — |
| POST | `/api/v1/internal/inventory/{sku_id}/release` | `inventory:release` | — |
| POST | `/api/v1/internal/inventory/{sku_id}/confirm` | `inventory:confirm` | — |

### 4.2 请求/响应

**GET `/api/v1/inventory`**（库存查询）

Query：`sku_id`（可选）、`keyword`（SKU 编号模糊，可选）、`page`、`page_size`。

响应 `data`（`InventoryPageOut`）：`items[]`（`InventoryOut`：`id`/`sku_id`/`sku_no`/`merchant_id`/`available`/`locked`/`sold`/`version`/`updated_at`）、`total`/`page`/`page_size`。

**GET `/api/v1/inventory/logs`**（库存流水）

Query：`sku_id`（可选）、`page`、`page_size`。响应 `data` 为流水分页（`biz_key`/`sku_id`/`op_type`（INIT/OCCUPY/RELEASE/CONFIRM/ADJUST/REFUND）/`quantity`/`before_available`/`after_available`/`before_locked`/`after_locked`/`biz_no`/`operator`/`remark`/`created_at`）。

**POST `/api/v1/inventory/{sku_id}/adjust`**（盘点调整，商家高权限）

请求体 `AdjustRequest`：`delta`（int，正=入库/负=出库，≠0，调整后 available 不得为负）、`remark`（可选）。

响应 `data`：`InventoryOut`（调整后库存快照）。

**内部端点（SYSTEM）**，请求体 `ReserveRequest`/`ReleaseRequest`/`ConfirmRequest`：`order_no`（幂等键组成部分，1-64）、`quantity`（int>0，≤100000）。

- `occupy` 响应 `data`（`ReservationOut`）：`order_no`/`sku_id`/`quantity`/`status`（RESERVED）/`available`/`locked`/`sold`
- `release` 响应 `data`：同 `ReservationOut`（`status`=RELEASED）
- `confirm` 响应 `data`：同 `ReservationOut`（`status`=CONFIRMED）
- 重复调用幂等（同一 order_no+sku_id 不重复生效）

## 5. Order Service（:8003）

### 5.1 端点表

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| POST | `/api/v1/orders` | `order:create` | — |
| GET | `/api/v1/orders` | `order:view_self` 或 `order:view_merchant` | — |
| GET | `/api/v1/orders/{order_no}` | `order:view_self` 或 `order:view_merchant` | — |
| POST | `/api/v1/orders/{order_no}/cancel` | `order:cancel_self` | — |
| POST | `/api/v1/orders/{order_no}/ship` | `order:ship` | — |
| POST | `/api/v1/orders/{order_no}/confirm` | `order:confirm_self` | — |
| GET | `/api/v1/internal/orders/{order_no}` | `order:view` | **SYSTEM** |
| POST | `/api/v1/internal/orders/{order_no}/timeout-cancel` | `order:cancel` | **SYSTEM** |
| POST | `/api/v1/internal/orders/{order_no}/auto-confirm` | `order:confirm` | **SYSTEM** |
| POST | `/api/v1/internal/orders/{order_no}/refunding` | `order:refund` | **SYSTEM** |
| POST | `/api/v1/internal/orders/cancel-expired` | `order:cancel` | **SYSTEM**（批量超时取消） |
| POST | `/api/v1/internal/orders/auto-confirm` | `order:confirm` | **SYSTEM**（批量自动确认） |

### 5.2 请求/响应

**POST `/api/v1/orders`**（创建订单，买家）

请求体 `OrderCreateRequest`：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| client_request_id | string | ✅ | 客户端幂等键（1-64，重复提交返回原订单） |
| items | array | ✅ | 下单明细（1-50 个，SKU 不可重复） |
| receiver_name | string | ✅ | 收货人（1-64） |
| receiver_phone | string | ✅ | 收货电话（5-32，**真实值输入，响应脱敏**） |
| receiver_address | string | ✅ | 收货地址（1-255） |
| remark | string | ❌ | 买家备注（≤255） |

`items[]` 元素：`sku_id`（int>0）、`quantity`（int>0，≤100000）。

响应 `data`（`OrderDetailOut`）：`order_no`、`status`（PENDING_PAYMENT）、`merchant_id`、`total_amount`（字符串，含运费）、`freight_amount`、`receiver_name`、`receiver_phone`（**已脱敏**，如 `139****5678`）、`receiver_address`、`created_at`、`expire_at`（30 分钟超时）、`shipped_at`(null)、`item_count`、`items[]`（`item_no`/`sku_id`/`sku_name`/`sku_price`/`quantity`/`subtotal`）、`status_logs[]`、`shipment`(null)。

**GET `/api/v1/orders`**（订单分页查询）

Query：`status`（可选，7 状态之一）、`page`、`page_size`。买家仅见自己的订单；商家仅见本商户订单。

响应 `data`（`OrderPageOut`）：`items[]`（`OrderOut`：`order_no`/`status`/`merchant_id`/`total_amount`/`freight_amount`/`receiver_name`/`receiver_phone`(脱敏)/`receiver_address`/`created_at`/`expire_at`/`shipped_at`/`item_count`）、`total`/`page`/`page_size`。

**GET `/api/v1/orders/{order_no}`**（订单详情）

响应 `data`：`OrderDetailOut`（含 `items[]`、`status_logs[]`（`from_status`/`to_status`/`operator`/`operator_type`/`remark`/`created_at`）、`shipment`（未发货为 null；已发货含 `shipment_no`/`order_no`/`company`/`tracking_no`/`status`/`shipped_at`））。

**POST `/api/v1/orders/{order_no}/cancel`**（取消，买家，仅待支付）

无请求体。响应 `data`（`OrderActionOut`）：`order_no`、`status`=CANCELLED（库存已回补）。重复取消幂等。

**POST `/api/v1/orders/{order_no}/ship`**（发货，商家）

请求体 `ShipRequest`：`carrier`（物流公司，1-64）、`tracking_no`（运单号，1-64）。

响应 `data`（`OrderActionOut`）：`order_no`、`status`=SHIPPED（物流单已创建）。重复发货幂等（返回已有物流单）。

**POST `/api/v1/orders/{order_no}/confirm`**（确认收货，买家）

无请求体。响应 `data`（`OrderActionOut`）：`order_no`、`status`=COMPLETED。重复确认幂等。

**订单状态枚举**：`PENDING_PAYMENT` → `PENDING_SHIPMENT`（支付成功）→ `SHIPPED`（发货）→ `COMPLETED`（确认收货）；`CANCELLED`（取消/超时）；`REFUNDING`（售后中）；`CLOSED`（退款完成）。

**内部端点（SYSTEM）**：`timeout-cancel`/`auto-confirm`（无请求体，幂等）；`refunding`（售后审核通过后迁移 REFUNDING，无请求体）；`cancel-expired`/`auto-confirm`（批量任务，无请求体，幂等）。

## 6. Payment Service（:8004）

### 6.1 端点表

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| POST | `/api/v1/payments` | `payment:create` | — |
| POST | `/api/v1/payments/callback` | `payment:callback` | **SYSTEM**（另验 HMAC 签名） |
| GET | `/api/v1/payments/{payment_no}` | `payment:view_self` | — |
| POST | `/api/v1/internal/payments/refund` | `payment:refund` | **SYSTEM** |

### 6.2 请求/响应

**POST `/api/v1/payments`**（发起支付，买家）

请求体 `PaymentCreateRequest`：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| order_no | string | ✅ | 订单号（1-64） |
| method | string | ✅ | `wechat` / `alipay` / `bankcard` |
| amount | Decimal | ✅ | 支付金额（>0，**必须与订单总额一致**，服务端核对防篡改） |

响应 `data`（`PaymentOut`）：`payment_no`、`order_no`、`method`、`amount`(字符串)、`status`（PENDING）、`paid_at`(null)、`created_at`。

**POST `/api/v1/payments/callback`**（模拟第三方支付回调，SYSTEM）

请求体 `PaymentCallbackRequest`：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| callback_id | string | ✅ | 回调流水 ID（1-64，**幂等去重键**，重复投递仅处理一次） |
| payment_no | string | ✅ | 支付单号（1-64） |
| trade_no | string | ✅ | 第三方渠道流水号（1-64） |
| amount | Decimal | ✅ | 支付金额（>0） |
| result | string | ✅ | `success` / `failed`（小写，与服务端常量一致；大写会被判定为失败） |
| timestamp | int | ✅ | 回调时间戳（秒，超出时间窗拒绝——防重放） |
| sign | string | ✅ | HMAC-SHA256 签名（十六进制） |

**签名算法**：`sign = HMAC-SHA256(PAYMENT_SIGN_SECRET, canonical)`，`canonical = f"{payment_no}|{trade_no}|{amount}|{result}|{timestamp}"`（amount 用两位小数字符串如 `"198.00"`，result 小写，均须与请求体一致）。

响应 `data`：`PaymentOut`（`status` 已变：`result`="success" 时 PENDING→SUCCESS，订单进入 PENDING_SHIPMENT；"failed" 时 PENDING→FAILED）。

**GET `/api/v1/payments/{payment_no}`**（支付查询，买家，仅自己的支付单）

响应 `data`：`PaymentOut`（`payment_no`/`order_no`/`method`/`amount`/`status`/`paid_at`/`created_at`）。

**POST `/api/v1/internal/payments/refund`**（退款，SYSTEM）

请求体 `PaymentRefundRequest`：`payment_no`（可选，缺省按订单解析唯一 SUCCESS 支付单）、`order_no`（必填）、`after_sale_no`（必填，**退款幂等键**——同一售后单只退一次）、`amount`（必填，全额，≤可退余额）。

响应 `data`（`PaymentRefundOut`）：退款结果（重复退款幂等返回同一结果）。

**支付状态枚举**：`PENDING` → `SUCCESS` / `FAILED`；退款后 `REFUNDED`。

## 7. Logistics Service（:8005）

### 7.1 端点表

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| GET | `/api/v1/logistics/shipments/{order_no}` | `logistics:view_self` | — |
| POST | `/api/v1/logistics/shipments/{order_no}/sync` | `logistics:sync` | **SYSTEM** |
| POST | `/api/v1/internal/shipments` | `logistics:create` | **SYSTEM** |
| GET | `/api/v1/internal/shipments/{order_no}` | `logistics:view` | **SYSTEM** |

### 7.2 请求/响应

**GET `/api/v1/logistics/shipments/{order_no}`**（买家查物流，仅自己的订单）

响应 `data`（`ShipmentOut`）：`shipment_no`/`order_no`/`company`/`tracking_no`/`status`/`shipped_at`/`created_at`。

**POST `/api/v1/logistics/shipments/{order_no}/sync`**（SYSTEM 模拟第三方回传）

请求体 `ShipmentSyncRequest`：`status`（`IN_TRANSIT` / `DELIVERED`，仅允许推进）。

响应 `data`：`ShipmentOut`（`status` 已更新）。

**POST `/api/v1/internal/shipments`**（创建物流单，SYSTEM——order-service 发货时调用）

请求体 `ShipmentCreateRequest`：`order_no`/`carrier`/`tracking_no`/`merchant_id`（防御校验）。

响应 `data`（`ShipmentCreateOut`）：`shipment_no`/`order_no`/`company`/`tracking_no`/`status`/`shipped_at`/`processed`（false=已存在，发货幂等）。

**GET `/api/v1/internal/shipments/{order_no}`**（内部查询，SYSTEM）：响应 `data` 同 `ShipmentOut`。

**物流状态枚举**：`SHIPPED` → `IN_TRANSIT` → `DELIVERED`。

## 8. After-Sale Service（:8006）

### 8.1 端点表

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| POST | `/api/v1/after-sales` | `after_sale:create` | — |
| GET | `/api/v1/after-sales` | `after_sale:view_self` / `after_sale:audit` / `after_sale:receive`（任一） | — |
| GET | `/api/v1/after-sales/{after_sale_no}` | 同上三权限任一 | — |
| POST | `/api/v1/after-sales/{after_sale_no}/review` | `after_sale:audit` | — |
| POST | `/api/v1/after-sales/{after_sale_no}/return-ship` | `after_sale:return_ship` | — |
| POST | `/api/v1/after-sales/{after_sale_no}/receive` | `after_sale:receive` | — |
| POST | `/api/v1/internal/after-sales/refund-retry` | `payment:refund` | **SYSTEM** |

### 8.2 请求/响应

**POST `/api/v1/after-sales`**（申请售后，买家）

请求体 `AfterSaleCreateRequest`：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| order_no | string | ✅ | 订单号 |
| type | string | ✅ | `REFUND_ONLY`（仅退款，订单须 PENDING_SHIPMENT）/ `RETURN_REFUND`（退货退款，订单须 SHIPPED/COMPLETED） |
| reason | string | ✅ | 申请原因（1-255） |
| items | array | ❌ | 退货退款明细（仅退款忽略，自动取整单快照） |

`items[]` 元素：`order_item_no`（订单明细号）、`quantity`（数量）。

响应 `data`（`AfterSaleOut`）：`after_sale_no`/`order_no`/`user_id`/`merchant_id`/`type`/`reason`/`refund_amount`(字符串)/`status`/`refund_payment_no`(null)/`rejected_reason`(null)/`return_company`(null)/`return_tracking_no`(null)/`return_shipped_at`(null)/`completed_at`(null)。

**GET `/api/v1/after-sales`**（售后分页查询）

Query：`status`（可选）、`order_no`（可选）、`page`、`page_size`。

响应 `data`（`AfterSalePageOut`）：`items[]`（`AfterSaleOut`）、`total`/`page`/`page_size`。

**GET `/api/v1/after-sales/{after_sale_no}`**：响应 `data` 同 `AfterSaleOut`。

**POST `/api/v1/after-sales/{after_sale_no}/review`**（商家审核）

请求体 `ReviewRequest`：`approve`（bool，true=通过；仅退款立即进入退款流程）、`reason`（驳回原因，`approve=false` 必填）。

响应 `data`：`AfterSaleOut`（`status`=REVIEW_PASSED / REVIEW_REJECTED(终态)）。

**POST `/api/v1/after-sales/{after_sale_no}/return-ship`**（买家填退货物流，审核通过后）

请求体 `ReturnShipRequest`：`company`（物流公司）、`tracking_no`（运单号）。

响应 `data`：`AfterSaleOut`（`status`=RETURN_SHIPPED，`return_company`/`return_tracking_no` 已填）。

**POST `/api/v1/after-sales/{after_sale_no}/receive`**（商家确认收到退货→退款）

无请求体。响应 `data`：`AfterSaleOut`（`status`=COMPLETED，`refund_payment_no` 已填；库存 sold→available 回补，退款记录唯一防重复）。

**售后状态枚举**：`PENDING_REVIEW` → `REVIEW_PASSED`（→ `RETURN_SHIPPED` 仅退货退款 → `COMPLETED`）/ `REVIEW_REJECTED`（终态）；退款中 `REFUNDING` → `COMPLETED`。

## 9. 权限→角色装配（seed 实际装配）

| 角色 | 权限（实际 seed 装配） |
|---|---|
| BUYER（11） | `order:create` `order:view_self` `order:cancel_self` `order:confirm_self` `payment:create` `payment:view_self` `after_sale:create` `after_sale:view_self` `after_sale:return_ship` `product:view` `logistics:view_self` |
| MERCHANT（9） | `product:create` `product:update` `inventory:view` `inventory:adjust` `order:view_merchant` `order:ship` `after_sale:audit` `after_sale:receive` `product:view` |
| SYSTEM（15） | `inventory:reserve` `inventory:release` `inventory:confirm` `order:view` `order:cancel` `order:confirm` `order:refund` `payment:callback` `payment:refund` `logistics:create` `logistics:view` `logistics:sync` `after_sale:view_self` `system:job` `system:mq`（等） |

> 明细与核对方法见 [docs/权限模型-permission-model.md](权限模型-permission-model.md)（与实际 `database/init/02-seed-data.sql` 装配一致，由 tests/test_database_integration.py 抽查）。

## 10. 手机号脱敏（敏感数据保护）

- **原则**：数据库保存真实手机号（`order_db.orders.receiver_phone`），业务内部使用真实值；**仅对外 API Response 出口脱敏**。
- **规则**：11 位手机号保留前 3 位、隐藏中间 4 位、保留后 4 位，如 `13812345678 → 138****5678`；已脱敏值不重复处理；非标准输入不异常、不泄露完整号码。
- **实现**：统一工具 `shared/masking.py::mask_phone`（shared 公共包），由 order-service application 层在构造 `OrderOut`/`OrderDetailOut` 时调用（`_list_out`/`_detail`，覆盖订单创建返回/订单列表/订单详情三处响应；物流、售后等响应不含手机号字段）。
- **不影响**：内部业务（订单创建存储、状态机、事件 payload、消费者）继续使用真实手机号；请求体 `receiver_phone` 仍为真实值输入。
- 测试：`tests/security/test_phone_masking.py`（9 用例，单元 + API 级 + OpenAPI + 日志静态检查）。

## 11. 请求/响应示例（真实可跑通格式）

**① 创建订单**（BUYER → 网关 8000 转发 order-service）

```
POST /api/v1/orders
Authorization: Bearer <BUYER JWT>
Content-Type: application/json

{
  "client_request_id": "pm-1725252001",
  "items": [{"sku_id": 4, "quantity": 2}],
  "receiver_name": "李四",
  "receiver_phone": "13912345678",
  "receiver_address": "北京市朝阳区演示路 88 号"
}
```

响应：

```json
{"code":0,"message":"ok","data":{
  "order_no":"SO202608251530001234A1","status":"PENDING_PAYMENT","merchant_id":1001,
  "total_amount":"158.00","freight_amount":"0.00",
  "receiver_name":"李四","receiver_phone":"139****5678","receiver_address":"北京市朝阳区演示路 88 号",
  "created_at":"2026-08-25T07:30:00","expire_at":"2026-08-25T08:00:00","shipped_at":null,
  "item_count":2,
  "items":[{"item_no":"SO202608251530001234A1-001","sku_id":4,"sku_name":"便携充电宝 10000mAh 黑色","sku_price":"79.00","quantity":2,"subtotal":"158.00"}],
  "status_logs":[{"from_status":null,"to_status":"PENDING_PAYMENT","operator":"buyer001","operator_type":"USER","remark":"创建订单","created_at":"2026-08-25T07:30:00"}],
  "shipment":null}}
```

**② 发起支付**（BUYER → payment-service）

```
POST /api/v1/payments
{"order_no":"SO202608251530001234A1","method":"alipay","amount":"158.00"}
```

响应 `data`：`{"payment_no":"PAY202608251530001234A1","order_no":"SO...","method":"alipay","amount":"158.00","status":"PENDING","paid_at":null,"created_at":"..."}`

**③ 支付回调**（SYSTEM + HMAC 签名 → payment-service）

```
POST /api/v1/payments/callback
Authorization: Bearer <SYSTEM JWT>

{
  "callback_id": "cb-1725252001001",
  "payment_no": "PAY202608251530001234A1",
  "trade_no": "trade-1725252001",
  "amount": "158.00",
  "result": "success",
  "timestamp": 1787700000,
  "sign": "<hmac-sha256 hex>"
}
```

`sign = HMAC-SHA256(PAYMENT_SIGN_SECRET, "PAY202608251530001234A1|trade-1725252001|158.00|success|1787700000")`。

响应 `data`：`PaymentOut`（`status`=SUCCESS，订单变为 PENDING_SHIPMENT）。

**④ 商家发货**（MERCHANT → order-service）

```
POST /api/v1/orders/SO202608251530001234A1/ship
{"carrier":"顺丰速运","tracking_no":"SF-2026082501"}
```

响应 `data`（`OrderActionOut`）：`order_no`、`status`=SHIPPED（物流单已创建，查询订单详情可见 `shipment`）。

**⑤ 确认收货**（BUYER）：`POST /api/v1/orders/{order_no}/confirm`（无 body）→ `status`=COMPLETED。

**⑥ 售后（仅退款）**（BUYER → after-sale-service）

```
POST /api/v1/after-sales
{"order_no":"SO...","type":"REFUND_ONLY","reason":"不想要了"}
```

响应 `data`：`AfterSaleOut`（`after_sale_no`/`status`=PENDING_REVIEW）。

**⑦ 商家审核通过**（MERCHANT）

```
POST /api/v1/after-sales/{after_sale_no}/review
{"approve":true,"reason":""}
```

→ 退款自动执行（SYSTEM），订单 `REFUNDING → CLOSED`，售后 `status`=COMPLETED，`refund_payment_no` 已填。

> 完整字段与枚举以各服务 `/openapi.json` 为准（Swagger UI：`http://localhost:8000/docs` 聚合网关转发目标；各服务直连 `/docs`）。

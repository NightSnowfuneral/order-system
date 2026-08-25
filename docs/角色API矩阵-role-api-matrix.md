# 角色 - API 权限矩阵（Role-API Matrix）

> 格式：角色 | 功能 | API | 权限 | 数据范围
> 配套：[角色模型-role-model.md](角色模型-role-model.md) / [权限模型-permission-model.md](权限模型-permission-model.md) / [数据隔离-data-isolation.md](数据隔离-data-isolation.md)
> 本矩阵为权限校验（网关 Permission Check）与数据隔离（服务层 Data Scope）的唯一依据
> 阶段18 审计：已与实际端点权限核对一致（BUYER 11 / MERCHANT 9 / SYSTEM 15，34 项权限）；权限校验实际位于各服务路由依赖（require_permission / require_any_permission），网关仅透传（见 [API文档-api.md](API文档-api.md)）。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、BUYER 权限矩阵

| 角色 | 功能 | API | 权限 | 数据范围 |
|---|---|---|---|---|
| BUYER | 浏览商品（分页查询） | `GET /api/v1/products` | `product:view` | 公共数据（下架商品不可见/不可购） |
| BUYER | 商品详情 | `GET /api/v1/products/{id}` | `product:view` | 公共数据（下架商品不可见/不可购） |
| BUYER | 创建订单 | `POST /api/v1/orders` | `order:create` | 只能使用自己的 `buyer_id`（请求体不得携带 user_id） |
| BUYER | 查询订单（列表） | `GET /api/v1/orders` | `order:view_self` | `order.buyer_id = current_user.id`，分页/状态/时间筛选 |
| BUYER | 订单详情 | `GET /api/v1/orders/{order_no}` | `order:view_self` | 校验 `order.buyer_id = current_user.id`，含明细+状态流转 |
| BUYER | 取消订单 | `POST /api/v1/orders/{order_no}/cancel` | `order:cancel_self` | 校验 `buyer_id` + 状态=PENDING_PAYMENT（F04） |
| BUYER | 发起支付 | `POST /api/v1/payments` | `payment:create` | 只能支付自己的订单（`order.buyer_id` 校验） |
| BUYER | 查询支付状态 | `GET /api/v1/payments/{payment_no}` | `payment:view_self` | `payment.user_id = current_user.id`（F05） |
| BUYER | 确认收货 | `POST /api/v1/orders/{order_no}/confirm` | `order:confirm_self` | 校验 `buyer_id` + 状态=SHIPPED（F07） |
| BUYER | 查询物流 | `GET /api/v1/logistics/shipments/{order_no}` | `logistics:view` | 只能查看自己订单的物流（经订单归属校验） |
| BUYER | 申请售后 | `POST /api/v1/after-sales` | `after_sale:create` | 只能对自己的订单申请（类型/原因/凭证可选） |
| BUYER | 填写退货物流 | `POST /api/v1/after-sales/{id}/return-ship` | `after_sale:return_ship` | `after_sale.buyer_id = current_user.id` |
| BUYER | 售后查询 | `GET /api/v1/after-sales`、`GET /api/v1/after-sales/{id}` | `after_sale:view_self` | `after_sale.buyer_id = current_user.id`（共享端点 require_any 之一） |

---

## 二、MERCHANT 权限矩阵

| 角色 | 功能 | API | 权限 | 数据范围 |
|---|---|---|---|---|
| MERCHANT | 创建商品（SPU+SKU） | `POST /api/v1/products` | `product:create` | `spu.merchant_id = current_user.merchant_id` |
| MERCHANT | 修改/上下架商品 | `PATCH /api/v1/products/{id}` | `product:update` | 校验 `spu.merchant_id` |
| MERCHANT | 商品查询 | `GET /api/v1/products` | `product:view` | `spu.merchant_id`（可选含本店维度） |
| MERCHANT | 库存查看 | `GET /api/v1/inventory/{sku_id}` | `inventory:view` | `sku → spu.merchant_id = merchant_id` |
| MERCHANT | 库存盘点（调整） | `POST /api/v1/inventory/{sku_id}/adjust` | `inventory:adjust` | `sku → spu.merchant_id` 校验（管理员=商家高权限，假设 #A1），写 inventory_log |
| MERCHANT | 商家订单列表 | `GET /api/v1/merchant/orders` | `order:view_merchant` | `order.merchant_id = merchant_id`，分页/状态/时间筛选（F10） |
| MERCHANT | 商家订单详情 | `GET /api/v1/orders/{order_no}` | `order:view_merchant` | 校验 `order.merchant_id` |
| MERCHANT | 发货 | `POST /api/v1/orders/{order_no}/ship` | `order:ship` | 校验 `merchant_id` + 状态=PENDING_SHIPMENT，填物流单号（F06） |
| MERCHANT | 售后审核 | `POST /api/v1/after-sales/{id}/review` | `after_sale:audit` | 售后单关联订单归属本商家（同意/拒绝）（F09） |
| MERCHANT | 确认收货 | `POST /api/v1/after-sales/{id}/receive` | `after_sale:receive` | 售后单关联订单归属本商家，确认收到退货并触发退款（退款由 SYSTEM 异步执行，幂等）（F09） |
| MERCHANT | 售后查询 | `GET /api/v1/after-sales`、`GET /api/v1/after-sales/{id}` | `after_sale:audit` 或 `after_sale:receive`（任一，require_any_permission） | 售后单关联订单归属本商家 |

---

## 三、SYSTEM 权限矩阵

| 角色 | 功能 | API | 权限 | 数据范围 |
|---|---|---|---|---|
| SYSTEM | 支付回调 | `POST /api/v1/payments/callback` | `payment:callback` | 签名验证 + 幂等键，无用户上下文（F05） |
| SYSTEM | 库存预占（下单） | `POST /internal/inventory/{sku_id}/occupy` | `inventory:reserve` | 服务间调用（order→inventory），幂等键 |
| SYSTEM | 库存释放（取消/超时/退款） | `POST /internal/inventory/{sku_id}/release` | `inventory:release` | 服务间调用，幂等键 |
| SYSTEM | 库存扣减确认（发货） | `POST /internal/inventory/{sku_id}/confirm` | `inventory:confirm` | 服务间调用，幂等键 |
| SYSTEM | 创建物流单（发货） | `POST /internal/logistics/shipments` | `logistics:create` | 服务间调用（order→logistics） |
| SYSTEM | 超时取消订单 | `POST /internal/orders/cancel-expired` | `system:job` | 定时任务（RabbitMQ 延迟消息+轮询兜底），幂等（F08） |
| SYSTEM | 自动确认收货 | `POST /internal/orders/auto-confirm` | `system:job` | 定时任务，发货超 7 天，幂等（P2） |
| SYSTEM | 支付成功通知订单 | `POST /internal/orders/notify-payment` | `system:callback` | 服务间调用（payment→order），幂等 |
| SYSTEM | 售后订单迁移退款中 | `POST /api/v1/internal/orders/{order_no}/refunding` | `order:refund` | 服务间调用（after-sale→order），已 REFUNDING 幂等返回（F09） |
| SYSTEM | 异步执行退款 | `POST /api/v1/internal/payments/refund` | `payment:refund` | 服务间调用（after-sale→payment），payment_refunds.after_sale_no 唯一幂等（F09） |
| SYSTEM | 售后退款重试 | `POST /api/v1/internal/after-sales/refund-retry` | `payment:refund` | 手动触发立即重试（SYSTEM 专属），各步骤幂等（F09） |
| SYSTEM | MQ 事件消费 | RabbitMQ 消费者 | `system:mq` | Outbox 事件处理，消费幂等（售后双事件：refund.completed → 订单 REFUNDING → CLOSED；after_sale.inventory_refund → 库存回补） |
| SYSTEM | 数据同步任务 | 内部任务 | `system:sync` | 预留（需求文档 3 系统职责） |

---

## 四、内部端点访问规则

| 规则 | 说明 |
|---|---|
| `/internal/**` 仅接受 `token_type=service`（service_token） | 普通 user JWT 访问返回 403（permission-model 5.2） |
| 服务间调用直连目标服务内部端点 | 不经过 gateway，携带 service_token + 幂等键 |
| 定时任务容器直接调用订单服务内部端点 | service_token 承载 `system:job` |

---

## 五、F01–F10 角色映射

| 编号 | 验收项 | 角色 | 验证要点 |
|---|---|---|---|
| F01 | 创建订单 | BUYER | 买家创建自己的订单（`buyer_id` 取自 JWT），商品存在且库存充足时成功，库存预占正确 |
| F02 | 库存不足 | BUYER | 库存不足时下单失败并返回明确错误，库存不变 |
| F03 | 并发下单 | 多个 BUYER | 多用户同时购买同一 SKU，原子扣减，不出现超卖 |
| F04 | 取消订单 | BUYER | 只能取消自己的待支付订单（`buyer_id` + 状态校验），库存正确回补 |
| F05 | 支付成功 | BUYER + SYSTEM | 买家发起支付；SYSTEM 回调（验签）后订单状态→待发货；重复回调幂等 |
| F06 | 订单发货 | MERCHANT | 商家对**本店**待发货订单发货，状态→待签收，锁定库存转已售 |
| F07 | 确认收货 | BUYER | 买家确认**自己的**待签收订单→已完成 |
| F08 | 超时取消 | SYSTEM | 待支付订单超 30 分钟由系统任务自动取消，库存回补 |
| F09 | 售后退款 | BUYER + MERCHANT + SYSTEM | 买家申请/填退货物流，商家审核/确认收货，SYSTEM 异步退款与库存回补（三重幂等），订单 REFUNDING → CLOSED |
| F10 | 订单查询 | BUYER / MERCHANT | 列表/详情正确，支持分页和状态筛选；BUYER 只见自己订单，MERCHANT 只见本店订单 |

---

## 六、权限-端点校验映射（网关用）

```
POST   /api/v1/orders                    → order:create        （BUYER）
GET    /api/v1/orders                    → order:view_self     （BUYER）
GET    /api/v1/orders/{order_no}         → order:view_self     （BUYER）或 order:view_merchant（MERCHANT）
POST   /api/v1/orders/{order_no}/cancel  → order:cancel_self
POST   /api/v1/orders/{order_no}/ship    → order:ship          （MERCHANT）
POST   /api/v1/orders/{order_no}/confirm → order:confirm_self  （BUYER）
GET    /api/v1/merchant/orders           → order:view_merchant （MERCHANT）
POST   /api/v1/payments                  → payment:create      （BUYER）
POST   /api/v1/payments/callback         → payment:callback    （SYSTEM，签名验证 + SYSTEM 身份）
GET    /api/v1/payments/{payment_no}      → payment:view_self   （BUYER，只能查自己的）
GET    /api/v1/products                  → product:view        （BUYER/MERCHANT，公共）
GET    /api/v1/products/{id}             → product:view
POST   /api/v1/products                  → product:create      （MERCHANT）
PATCH  /api/v1/products/{id}             → product:update      （MERCHANT）
GET    /api/v1/inventory/{sku_id}        → inventory:view      （MERCHANT）
POST   /api/v1/inventory/{sku_id}/adjust → inventory:adjust    （MERCHANT）
POST   /api/v1/after-sales               → after_sale:create   （BUYER）
POST   /api/v1/after-sales/{id}/review   → after_sale:audit    （MERCHANT）
POST   /api/v1/after-sales/{id}/return-ship        → after_sale:return_ship（BUYER）
POST   /api/v1/after-sales/{id}/receive            → after_sale:receive    （MERCHANT）
GET    /api/v1/after-sales              → after_sale:view_self / audit / receive（任一；BUYER 只查自己、MERCHANT 只查本商户）
GET    /api/v1/after-sales/{id}         → 同上
GET    /api/v1/logistics/shipments/{order_no} → logistics:view（BUYER/MERCHANT 按隔离）
POST   /internal/orders/cancel-expired   → system:job          （SYSTEM）
POST   /internal/orders/auto-confirm     → system:job          （SYSTEM）
POST   /internal/orders/notify-payment   → system:callback     （SYSTEM）
POST   /internal/orders/{order_no}/refunding → order:refund    （SYSTEM）
POST   /internal/payments/refund         → payment:refund      （SYSTEM）
POST   /internal/after-sales/refund-retry → payment:refund     （SYSTEM）
POST   /internal/inventory/{sku_id}/occupy|release|confirm → inventory:reserve|release|confirm（SYSTEM）
POST   /internal/logistics/shipments     → logistics:create    （SYSTEM）
```

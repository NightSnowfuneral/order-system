# 数据隔离规则（Data Isolation）

> 来源：需求文档 7.3 安全要求 + 本阶段角色模型
> 原则：Data Scope 过滤在业务服务 Repository 层**强制拼接**，不可由请求参数覆盖
> 配套：[角色模型-role-model.md](角色模型-role-model.md) / [权限模型-permission-model.md](权限模型-permission-model.md) / [角色API矩阵-role-api-matrix.md](角色API矩阵-role-api-matrix.md)
> 阶段18 审计：已与实际实现核对——Data Scope 在业务服务 application 层强制（BuyerDataScope/MerchantDataScope），越权返回 403/404；SystemDataScope 已定义但服务未使用（见 [假设差异-assumptions.md](假设差异-assumptions.md) A2）。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、隔离依据

Data Scope 依据 **JWT 声明**（gateway 验签后透传）而非请求体：

- `user_id`：当前登录用户 ID
- `merchant_id`：当前商家 ID（BUYER 为 null）
- `roles` / `permissions`：角色与权限（权限矩阵见 [角色API矩阵-role-api-matrix.md](角色API矩阵-role-api-matrix.md)）

> 设计假设（#A2）：**一个订单只归属单一商家**（`order.merchant_id`）。需求文档未定义多店铺/跨店订单，此假设保证 MERCHANT 隔离可行；跨店订单演进方案记录于 [需求矩阵-requirements-matrix.md](需求矩阵-requirements-matrix.md)。

---

## 二、BUYER 数据隔离

**规则：只能访问 buyer_id = 当前 user_id 的数据。**

| 数据 | 隔离条件 | 涉及接口 |
|---|---|---|
| 订单 order | `order.buyer_id = current_user.id` | 订单列表 / 详情 / 取消 / 确认收货 |
| 订单明细 order_item | 经 order_id 关联，继承订单隔离 | 订单详情 |
| 订单状态日志 order_status_log | 经 order_id 关联，继承订单隔离 | 状态流转查询 |
| 支付 payment | `payment.buyer_id = current_user.id` | 发起支付 / 支付状态查询 |
| 售后 after_sale | `after_sale.buyer_id = current_user.id` | 申请售后（仅限自己的订单）/ 填退货物流 / 售后查询 |
| 物流 logistics_shipment | 经 order_id 关联：只能查看自己订单的物流 | 物流查询 |
| 商品 product/sku | **公共数据**，无需隔离（下架商品不可见/不可购买） | 商品浏览 / 详情 |

**强制校验点**（除 WHERE 过滤外，单条操作必须显式校验归属）：

- 取消订单：`order.buyer_id = user_id` 且状态 = PENDING_PAYMENT（F04）
- 确认收货：`order.buyer_id = user_id` 且状态 = SHIPPED（F07）
- 发起支付：只能支付自己的订单（`order.buyer_id = user_id`）
- 申请售后：只能对自己的订单申请（`order.buyer_id = user_id`）

---

## 三、MERCHANT 数据隔离

**规则：只能访问 merchant_id = current_user.merchant_id 的数据。**

| 数据 | 隔离条件 | 涉及接口 |
|---|---|---|
| 商品 spu / sku | `spu.merchant_id = current_user.merchant_id` | 商品创建 / 上下架 / 修改 / 查询 |
| 库存 inventory | 经 `sku_id → sku → spu.merchant_id` 校验归属 | 库存查看 / 盘点调整 |
| 订单 order | `order.merchant_id = current_user.merchant_id` | 商家订单列表 / 详情 / 发货 |
| 订单明细 order_item | 经 order_id 关联，继承订单隔离 | 商家订单详情 |
| 支付 payment | 经 `payment.order_no → order.merchant_id` 校验归属 | 支付状态查看 |
| 售后 after_sale | `after_sale.merchant_id = current_user.merchant_id`（落库时从订单带入 merchant_id） | 售后审核 / 确认收货 / 售后查询 |
| 物流 logistics_shipment | 经 `order_no → order.merchant_id` 校验归属 | 物流创建 / 查询 |

**强制校验点**（单条操作显式校验归属）：

- 发货：`order.merchant_id = merchant_id` 且状态 = PENDING_SHIPMENT（F06）
- 售后审核/确认收货：`after_sale.merchant_id = merchant_id`（F09）
- 售后查询：共享查询端点，买家需 `after_sale:view_self`，商家需 `after_sale:audit` 或 `after_sale:receive` **任一**；数据隔离在服务层按 user_id / merchant_id 强制过滤
- 库存盘点：`sku → spu.merchant_id = merchant_id`（管理员=商家高权限操作，假设 #A1）

---

## 四、SYSTEM 数据隔离

**规则：系统内部调用，使用 service_token，无用户上下文、无数据范围限制（白名单端点）。**

| 类别 | 端点 | 约束 |
|---|---|---|
| 内部 REST 端点 | `/internal/**` | 仅接受 `token_type=service` 的 service_token；**禁止普通 user JWT** |
| 支付回调 | `POST /api/v1/payments/callback` | 签名验证 + 幂等键；回调不带用户上下文，以回调签名校验来源 |
| 定时任务 | `/internal/orders/cancel-expired`、`/internal/orders/auto-confirm` | service_token 调用，任务执行幂等 |
| MQ 消费 | RabbitMQ 消费者 | 消费 Outbox 事件，处理幂等 |

**服务间边界**：

- 服务之间禁止直接访问其他服务数据库（各服务独立库）；
- 服务间仅通过 REST API（service_token）+ RabbitMQ Event 通信；
- 服务间调用的内部端点仅承载系统级操作（库存预占/释放/确认、物流创建、支付通知）。

---

## 五、数据隔离清单总览（按数据表）

| 数据表 | 归属服务 | BUYER 隔离 | MERCHANT 隔离 | SYSTEM |
|---|---|---|---|---|
| user / role / permission / user_role / role_permission | gateway | —（登录/签发） | — | service_token 管理 |
| category | product-service | 公共可读 | 归属校验（管理） | — |
| spu | product-service | 公共可读（仅上架可购） | `spu.merchant_id` | — |
| sku | product-service | 公共可读（仅上架可购） | `sku → spu.merchant_id` | — |
| inventory | inventory-service | 不可见（内部） | `sku → spu.merchant_id` | 内部操作（occupy/release/confirm） |
| inventory_log | inventory-service | 不可见 | 经 SKU 归属校验 | 内部 |
| order | order-service | `order.buyer_id` | `order.merchant_id` | 定时任务（超时/自动确认） |
| order_item | order-service | 继承订单 | 继承订单 | 内部 |
| order_status_log | order-service | 继承订单 | 继承订单 | 内部 |
| payment | payment-service | `payment.buyer_id` | 经订单归属 | 回调/退款 |
| payment_refund | payment-service | 不可见 | 不可见 | 退款执行（SYSTEM，after_sale_no 幂等） |
| logistics_shipment | logistics-service | 经订单归属 | 经订单归属 | 内部 |
| after_sale | after-sale-service | `after_sale.buyer_id` | `after_sale.merchant_id` | 内部（退款重试/消费） |
| after_sale_item | after-sale-service | 继承售后单 | 继承售后单 | 内部 |
| after_sale_log | after-sale-service | 继承售后单 | 继承售后单 | 内部 |

---

## 六、防越权设计要点

1. **Repository 层强制拼接隔离条件**：查询/更新 SQL 必须包含 `buyer_id = :user_id` 或 `merchant_id = :merchant_id`（来自 JWT 透传上下文），**请求参数中的 ID 仅作业务键，不作隔离依据**。
2. **写操作显式校验归属**：取消/确认/支付/售后等单条写操作，先按主键+隔离条件定位记录，定位失败返回 404（防探测）。
3. **网关层权限校验 + 服务层数据过滤双层保障**：即使绕过网关直连业务服务，缺少 Data Scope 过滤也会导致失败——服务层不信任请求体中的用户身份。
4. **敏感数据脱敏**：手机号等字段在 API 响应层脱敏展示（`138****1234`），与隔离规则无关但同属安全要求（需求文档 7.3）。

# API 文档（与实际 OpenAPI 一致）

> 阶段18 审计：本文档逐条核对各服务 `app/api/` 下实际路由代码（FastAPI 路由装饰器、路径前缀、权限依赖、角色收窄），与实际 OpenAPI（`/openapi.json` / `/docs`）一致。内部端点仅列出实际存在的路径；未实现的接口一律不列。

## 1. 通用约定

- **统一前缀**：业务端点 `/api/v1/...`；内部端点 `/api/v1/internal/...`。
- **认证**：`Authorization: Bearer <JWT>`（HS256，`JWT_SECRET` 签名；payload：`user_id`/`username`/`roles`/`permissions`/`merchant_id`/`token_type`）。无注册/登录接口，token 由服务端签发。
- **鉴权依赖**：`require_permission(permission, roles=None)`（单权限，`roles` 为可选角色收窄，如 `roles=["SYSTEM"]`）；`require_any_permission(*permissions)`（任一权限即可；为 order/payment/after-sale 三服务各自 `api/deps.py` 中的实现）。
- **角色**：`BUYER` / `MERCHANT` / `SYSTEM`。
- **统一响应结构**：业务成功 `{"code": 0, "message": "ok", "data": {...}}`；失败 `{"code": <业务码>, "message": <原因>}`。HTTP 状态：200 成功；403 权限不足；404 不存在/不可见（越权不区分 403/404，避免枚举）；40910 库存不足（F02/F03 实际观察）；50300 网关下游不可达（Gateway 转发失败时实际响应码）。
- **请求 ID**：Gateway 中间件透传 `x-request-id`（透传白名单含 `authorization`/`content-type`/`x-request-id`/`user-agent`）。
- **唯一对外入口**：Gateway `http://localhost:8000`。各服务直连端口（8001-8006）仅供容器内部网络互访与测试；Gateway 拦截 `/api/v1/internal/*`（404 `{"code":40400,"message":"not found"}`），内部端点不对外暴露。

## 2. Gateway（:8000）

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/health` | 无 | 健康检查 |
| 任意 | `/api/v1/{path:path}` | 无（透传） | 反向代理：products/categories → product-service:8001；inventory → :8002；orders → :8003；payments → :8004；logistics → :8005；after-sales → :8006 |
| 任意 | `/api/v1/internal/*` | — | **拦截 404**（不对外暴露） |

## 3. Product Service（:8001）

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

## 4. Inventory Service（:8002）

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| GET | `/api/v1/inventory` | `inventory:view` | — |
| GET | `/api/v1/inventory/logs` | `inventory:view` | — |
| POST | `/api/v1/inventory/{sku_id}/adjust` | `inventory:adjust` | — |
| POST | `/api/v1/internal/inventory/{sku_id}/occupy` | `inventory:reserve` | — |
| POST | `/api/v1/internal/inventory/{sku_id}/release` | `inventory:release` | — |
| POST | `/api/v1/internal/inventory/{sku_id}/confirm` | `inventory:confirm` | — |

## 5. Order Service（:8003）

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

## 6. Payment Service（:8004）

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| POST | `/api/v1/payments` | `payment:create` | — |
| POST | `/api/v1/payments/callback` | `payment:callback` | **SYSTEM**（另验 HMAC 签名） |
| GET | `/api/v1/payments/{payment_no}` | `payment:view_self` | — |
| POST | `/api/v1/internal/payments/refund` | `payment:refund` | **SYSTEM** |

## 7. Logistics Service（:8005）

| 方法 | 路径 | 权限 | 角色 |
|---|---|---|---|
| GET | `/health` | 无 | — |
| GET | `/api/v1/logistics/shipments/{order_no}` | `logistics:view_self` | — |
| POST | `/api/v1/logistics/shipments/{order_no}/sync` | `logistics:sync` | **SYSTEM** |
| POST | `/api/v1/internal/shipments` | `logistics:create` | **SYSTEM** |
| GET | `/api/v1/internal/shipments/{order_no}` | `logistics:view` | **SYSTEM** |

## 8. After-Sale Service（:8006）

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

## 11. 请求示例（以实际验收用例为准）

下单（Gateway 透传 → order-service）：

```
POST /api/v1/orders
Authorization: Bearer <BUYER JWT>
Content-Type: application/json
{
  "sku_id": 1001,
  "quantity": 2,
  "receiver_name": "张三",
  "receiver_phone": "13800000000",
  "receiver_address": "北京市海淀区"
}
```

支付回调（SYSTEM + HMAC 签名）：

```
POST /api/v1/payments/callback
Authorization: Bearer <SYSTEM JWT>
Content-Type: application/json
{ "payment_no": "...", "callback_id": "...", "status": "SUCCESS", "amount": "400.00", "sign": "<hmac>" }
```

> 完整请求/响应字段与枚举见各服务 `/openapi.json`（Swagger UI：`http://localhost:8000/docs` 聚合网关转发目标；各服务直连 `/docs`）。

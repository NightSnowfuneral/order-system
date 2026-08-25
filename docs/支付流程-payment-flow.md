# 支付流程（需求 5.4 模拟支付）

模拟支付，不接真实第三方渠道：发起支付 → 模拟第三方回调 → 支付状态终态化 →
PaymentSucceeded 事件（Outbox → RabbitMQ）→ order-service 消费推进订单。

> 阶段18 审计：已与实际实现核对一致（HMAC 签名回调 / callback_id 幂等 / 重复回调仅处理一次，F05 实测）；回调接口以 SYSTEM 角色 JWT + `payment:callback` 鉴权（非 service_token）。

## 一、角色与权限

| 角色 | 动作 | 端点 | 权限 |
|---|---|---|---|
| BUYER | 发起支付 | `POST /api/v1/payments` | `payment:create` |
| BUYER | 查询自己的支付状态 | `GET /api/v1/payments/{payment_no}` | `payment:view_self` |
| SYSTEM | 接收支付回调 | `POST /api/v1/payments/callback` | `payment:callback`（roles=[SYSTEM] 收窄） |
| SYSTEM | 执行退款（售后协调） | `POST /api/v1/internal/payments/refund` | 内部端点仅 SYSTEM（BUYER/MERCHANT 403） |
| SYSTEM | 服务间订单查询（验证订单） | `GET /api/v1/internal/orders/{order_no}` | `order:view` |

普通 BUYER / MERCHANT 不能调用 callback：权限仅装配给 SYSTEM 角色 + 端点
roles=[SYSTEM] 双重收窄。

## 二、状态与渠道

- 支付状态：`PENDING` → `SUCCESS` / `FAILED`；`SUCCESS` → `REFUNDED`（售后退款，终态不可变，PaymentStateMachine）
- 渠道：`wechat`（微信）/ `alipay`（支付宝）/ `bankcard`（银行卡）
- 回调结果：`success` / `failed`

## 三、发起支付（POST /api/v1/payments）

1. 校验请求（order_no / 渠道 / 金额 Decimal）
2. 调 order-service 内部端点验证订单：存在、状态=PENDING_PAYMENT、
   属于当前买家、金额与订单总额一致（防篡改）
3. 创建支付单（`PAY` + 时间戳 + 随机段，状态 PENDING）
4. 返回支付单号（同一订单可多次发起：失败重试，order_no 不唯一）

## 四、支付回调（POST /api/v1/payments/callback）

模拟第三方异步通知，必须依次：

1. **验证签名**：`sign = HMAC-SHA256(callback_sign_secret, payment_no|trade_no|amount|result|timestamp)`，
   恒定时间比较；时间戳超出 ±300s 时间窗拒绝（防重放）
2. **验证 payment_no**：支付单存在，否则 404
3. **验证订单**：成功回调时订单仍为 PENDING_PAYMENT（已取消/已支付 → 记 FAILED 不发事件）；
   回调金额与支付单金额一致
4. **判断是否已处理**：支付状态已终态（SUCCESS/FAILED）→ 直接返回当前状态
5. **已成功直接返回成功**：不重复更新状态、不重复发事件
6. **未处理才更新支付状态**：PENDING → SUCCESS（记 paid_at）/ FAILED
7. **发送 PaymentSucceeded 事件**：Outbox 同事务写入（aggregate_type=payment，
   payload 含 payment_no / order_no / amount / method / trade_no / paid_at）
8. **order-service 收到事件**：PENDING_PAYMENT → PENDING_SHIPMENT（OrderStateMachine
   transition，幂等：已 PENDING_SHIPMENT 直接返回，不重复写状态日志）

## 五、幂等设计（回调必须幂等）

| 层 | 幂等键 | 机制 |
|---|---|---|
| 支付状态 | `payment_no` 唯一 | 状态机终态不可变；重复回调（含不同 callback_id）直接返回已处理结果 |
| 回调去重 | `payment_callbacks.callback_id` 唯一 | 同一笔通知重复投递预查拦截 + UK 兜底（并发 IntegrityError → 回滚返回已处理） |
| 事件消费 | 状态机幂等 | 订单已 PENDING_SHIPMENT 再收事件直接返回，状态日志不重复 |
| 退款执行 | `after_sale_no`（payment_refunds 唯一） | 重复退款请求直接返回已退款结果；超额退款 409（refunded_amount 守卫） |

验收：第一次 callback / 第二次相同 / 第三次相同 —— 支付状态只更新一次、
PaymentSucceeded 事件只发一次、订单 PENDING_PAYMENT→PENDING_SHIPMENT 只迁移一次。

## 六、事件链路

```
payment-service                 order-service
┌─────────────────────┐         ┌──────────────────────────────┐
│ callback 成功        │         │ RabbitMQConsumer             │
│   ↓ 同事务           │         │ queue=payment.succeeded      │
│ payments=SUCCESS    │         │   ↓ handler                  │
│ + Outbox            │         │ process_payment_succeeded()  │
│   PaymentSucceeded  │  MQ     │   → PENDING_PAYMENT          │
│ OutboxRelay(1s) ────┼─────────┼──▶ → PENDING_SHIPMENT        │
└─────────────────────┘         └──────────────────────────────┘
```

- 发布：payment-service OutboxRelay 后台线程（publisher confirm，失败指数退避）
- 消费：order-service 后台线程（手动 ack + 有限重试 + DLQ + Redis 事件幂等）

## 七、失败场景

| 场景 | 结果 |
|---|---|
| 验签失败 / 时间戳超窗 | 400（不处理） |
| payment_no 不存在 | 404 |
| 回调金额与支付单不一致 | 400 |
| 成功回调但订单已取消/已支付 | 支付记 FAILED（不发成功事件） |
| 回调 result=failed | 支付 FAILED（终态，可重新发起支付） |
| 已 FAILED 再收成功回调 | 幂等返回 FAILED（终态不可逆） |
| 已取消订单收到 PaymentSucceeded 事件 | 冲突异常 → MQ 重试 → DLQ 留痕（人工确认） |

## 八、退款（售后执行，F09）

> 由 after-sale-service 同步调用：先调 order-service `POST /api/v1/internal/orders/{order_no}/refunding`
> 将订单置为 REFUNDING，再调本端点执行退款；内部端点仅 SYSTEM（BUYER/MERCHANT 403）。

`POST /api/v1/internal/payments/refund`（SYSTEM，幂等键 = after_sale_no）

1. **解析支付单**：`payment_no` 可选；缺省按 `order_no` 解析该订单**最新一笔 SUCCESS** 支付单
   （同一订单可多次发起支付，以最后成功的为准）
2. **校验**：支付单存在且状态 SUCCESS（未支付 / 已 REFUNDED 不可退款）；退款金额 > 0
3. **超额守卫**：`refunded_amount + 本次退款金额 > 原支付金额` → **409**（防超退）
4. **幂等**：按 `after_sale_no` 判重（payment_refunds 唯一），重复退款请求返回已退款结果
5. **落库（同一本地事务）**：写 `payment_refunds` 记录（after_sale_no / payment_no / amount），
   `refunded_amount` 累加；支付状态 `SUCCESS → REFUNDED`（终态，PaymentStateMachine 幂等）
6. 返回成功 → after-sale-service 售后状态 → COMPLETED + 双 Outbox 事件
   （`refund.completed` 驱动订单关闭、`after_sale.inventory_refund` 驱动库存回补）

| 场景 | 结果 |
|---|---|
| 重复退款（同 after_sale_no） | 幂等返回已退款结果，不重复扣减 |
| refunded_amount 累计超额 | 409（超额守卫） |
| 支付单非 SUCCESS | 400（未支付）/ 幂等返回（已 REFUNDED 终态） |
| BUYER / MERCHANT 直接调用 | 403（内部端点仅 SYSTEM） |

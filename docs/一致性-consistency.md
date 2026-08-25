# 一致性设计（Consistency）

> 依据：需求矩阵-requirements-matrix.md 第六、七章 + 阶段0 总规则（禁止分布式事务框架）
> 目标：不引入分布式事务框架，通过「本地事务 + Outbox 可靠发布 + RabbitMQ 可靠消费 + 幂等 + 补偿/对账」达成最终一致
> 配套：架构-architecture.md / 订单流程-order-flow.md / 支付流程-payment-flow.md / 库存流程-inventory-flow.md
> 本文档含 C-8 实现事实（六事件 / 消息信封 / Outbox relay / 消费重试与 DLQ / 幂等 / 权限）
> 阶段18 审计：已与实际实现核对一致（Outbox relay / publisher confirm / consumer ack / 重试与 DLQ / Redis 消费幂等 / 补偿）；C-8 e2e 4/4 PASS（tests/test_event_consistency.py）。
> 更新：2026-08-24（C-8）；阶段18 审计更新：2026-08-25

---

## 一、一致性层次总纲

```
┌─────────────────────────────────────────────────────────┐
│ 第 1 层：本地事务（单服务单库）                            │
│   业务表 + outbox_events 同一事务提交                      │
├─────────────────────────────────────────────────────────┤
│ 第 2 层：幂等（接口级 + 消费级）                           │
│   状态机守卫 + DB 唯一约束 + Redis 消费幂等键              │
├─────────────────────────────────────────────────────────┤
│ 第 3 层：Outbox 可靠发布（本地事务 + RabbitMQ publisher confirm）│
│   不丢事件、不假发事件                                    │
├─────────────────────────────────────────────────────────┤
│ 第 4 层：可靠消费（manual ack + 有限重试 + 死信 + 消费幂等） │
│   不重不丢，重试有界                                     │
├─────────────────────────────────────────────────────────┤
│ 第 5 层：补偿与对账（同步失败补偿 + 对账任务兜底）           │
│   收敛一切残留不一致                                      │
└─────────────────────────────────────────────────────────┘
```

**一致性语义**：核心链路（下单、取消、支付回调、发货、确认、退款）对外呈现**同步结果**（主链路同步 REST + 幂等键），后台收敛（发货库存确认、退款后订单/库存状态）为**最终一致**（Outbox 事件）。用户可感知的每一次写操作要么同步成功，要么明确失败且状态可恢复。

---

## 二、领域事件与消息规范（C-8）

### 2.1 六领域事件（业务事件，走 Outbox + MQ）

| 事件类型 | 生产者（同事务写 outbox） | 队列（routing_key=队列名） | 消费者 | 事件语义 |
|---|---|---|---|---|
| `OrderCreated` | order-service | `order.created` | 无（事件溯源/扩展位） | 下单成功（业务数据 + outbox 同事务） |
| `OrderCancelled` | order-service | `order.cancelled` | 无（事件溯源/扩展位） | 取消成功（含超时取消） |
| `PaymentSucceeded` | payment-service | `payment.succeeded` | **order-service** | 支付成功 → 订单 PENDING_PAYMENT→PENDING_SHIPMENT（状态机，幂等） |
| `OrderShipped` | order-service | `order.shipped` | **inventory-service** | 发货成功 → 库存确认：RESERVED→CONFIRMED、locked→sold（幂等） |
| `InventoryReleased` | inventory-service | `inventory.released` | 无（对账/扩展位） | 预占释放（取消/超时/仅退款同步触发；与释放动作同事务） |
| `RefundCompleted` | after-sale-service | `refund.completed` | **order-service** | 退款完成 → 订单 REFUNDING→CLOSED（状态机，幂等） |

> 内部队列 `after_sale.inventory_refund`（after-sale-service → inventory-service）：退款完成时与 `RefundCompleted`
> 同事务写两行 outbox（relay 直连队列无法 fan-out，一事件一行），驱动库存回补（仅退款=释放锁定；退货退款=已售回可售）。

**aggregate_id 语义**：OrderCreated/OrderCancelled/OrderShipped/InventoryReleased → `order_no`；
PaymentSucceeded → `payment_no`；RefundCompleted → `after_sale_no`（payload 内附 order_no 供关联）。

**关键事件语义**：
- **发货 = 确认**：OrderShipped 消费者将预占 RESERVED→CONFIRMED（locked→sold）——发货事件**不是**释放；
- **释放（release）只发生在取消/超时/仅退款**：同步 HTTP release（写 InventoryReleased 事件）；
- **退货退款回补（refund）**：sold→available（biz_no=after_sale_no），由 after_sale.inventory_refund 事件驱动。

### 2.2 消息信封（每条事件消息必须包含）

| 字段 | 说明 |
|---|---|
| `event_id` | UUID，全局唯一，**消费幂等键**；发布校验缺失即拒绝（ValueError） |
| `event_type` | 事件类型（上表六事件） |
| `aggregate_type` | 聚合类型（order / payment / after_sale / inventory） |
| `aggregate_id` | 聚合标识（见上） |
| `trace_id` | 链路追踪 ID：继承请求 X-Request-ID（request_id），经 relay 传递到事件；消费者处理期间 `request_id_var` 续链（日志/动作同链路） |
| `occurred_at` | 事件发生时间（= outbox 行 created_at，UTC） |
| `payload` | 业务负载（含 order_no、merchant_id、items 等） |

```json
{
  "event_id": "65c282ea-ef71-44e8-a477-c5679e33e574",
  "event_type": "OrderShipped",
  "aggregate_type": "order",
  "aggregate_id": "SO20260824...",
  "trace_id": "trace-e2e-order-A",
  "occurred_at": "2026-08-24T03:53:25.000000",
  "payload": {"order_no": "SO...", "merchant_id": 1001, "carrier": "顺丰速运",
              "tracking_no": "SF001", "shipped_at": "...", "items": [{"sku_id": 1, "quantity": 2}]}
}
```

### 2.3 权限：MQ 消费者属于 SYSTEM 内部能力

- 消费事件所需权限统一为 `system:mq`（ROLE_SYSTEM 专属，见 权限模型-permission-model.md）；
- 普通 BUYER / MERCHANT **不能伪造系统事件**：服务间事件只经 Outbox relay 发布，
  业务 API 不提供任何「模拟事件」端点；SYSTEM 角色 token 由服务持有（JWT_SECRET 一致签发）；
- 事件消费幂等键写入 Redis（`<service>:consumed:{event_id}`）——消费者身份与 SYSTEM 绑定。

---

## 三、幂等设计规范

### 3.1 三类幂等机制

| 机制 | 实现 | 适用 |
|---|---|---|
| A. 状态机守卫 | 迁移合法性校验（Domain 层），非法/重复迁移返回幂等成功 | 订单/支付/售后状态变更 |
| B. DB 唯一约束 | 业务键唯一索引（幂等表/日志表），重复插入捕获唯一冲突 | inventory_log.biz_key、outbox.event_id、payment_refunds.after_sale_no |
| C. 请求幂等键 | 调用方生成键 + 响应缓存（返回首次处理结果） | 创建订单 client_request_id、退款 after_sale_no |

### 3.2 幂等键注册表（全局唯一约定）

| 业务 | 幂等键 | 机制 | 归属服务 |
|---|---|---|---|
| 创建订单 | client_request_id（客户端生成） | C + B（order 表唯一列） | order |
| 库存预占/释放/确认 | order_no + sku_id + op | B（inventory_log.biz_key 唯一） | inventory |
| 库存售后退补（退货退款） | after_sale_no + sku_id + refund（biz_no=after_sale_no） | B（inventory_log.biz_key 唯一） | inventory |
| 库存释放（仅退款，复用取消链路） | order_no + sku_id + release（biz_no=order_no） | B（inventory_log.biz_key 唯一） | inventory |
| 支付单创建 | order_no + method（唯一） | B（payment 唯一约束） | payment |
| 支付回调 | payment_no | A + B | payment |
| 支付通知订单 | payment_no | A（订单状态机） | order |
| 取消/确认收货 | order_no | A | order |
| 超时取消 | order_no | A + Redis 锁 | order |
| 订单进入退款中 | after_sale_no | A（订单状态机 REFUNDING 守卫） | order |
| 退款执行 | after_sale_no | B（payment_refunds.after_sale_no 唯一） | payment |
| **事件消费（C-8）** | **event_id（Redis `<service>:consumed:{event_id}`，TTL 24h）** | **Redis 消费幂等 + 业务状态机/唯一约束兜底** | order / inventory |
| 物流单创建 | order_no | B（logistics 唯一） | logistics |

### 3.3 事件消费幂等（C-8 实现语义）

```
消费流程（RabbitMQConsumer._on_message）：
 1. 校验消息信封（event_id / trace_id 缺失 → 直接进 DLQ，reason=missing-id）
 2. 幂等检查：Redis is_processed(event_id)？
      └─ 已处理过（键存在）→ 直接 ack 跳过（不重复执行业务）
 3. trace_id 续链：request_id_var.set(trace_id)
 4. handler 执行业务（状态机守卫 + DB 唯一约束兜底）
 5. 成功 → mark_processed(event_id) + ack
 6. 失败 → 有限重试（见 §5）→ 超限进 DLQ
```

**关键：幂等键只在处理成功后写入（不做 SETNX 提前占位）**：
- 重复消息（同 event_id 已成功）→ 命中键直接跳过；
- 失败重试的消息 → 键不存在，可再次执行（重试必须可重试）；
- 若用 SETNX 提前占位，处理中崩溃后重投会被幂等键误跳过 → **丢消息**（at-least-once 语义被破坏）。
- 并发重复投递（check-then-act 竞态）下可能双执行 → at-least-once，正确性由业务侧状态机 / DB 唯一约束兜底；
- Redis 故障 → is_processed 返回 False 放行（辅助层降级，不阻塞消费）。

---

## 四、Outbox 可靠发布机制（C-8 实现）

### 4.1 适用服务

order-service、payment-service、after-sale-service、inventory-service 各一张 `outbox_events` 表
（结构见 架构-architecture.md 第七节 / 数据库-database.md）。

### 4.2 发布流程

```mermaid
sequenceDiagram
    autonumber
    participant SVC as 业务服务
    participant DB as 本地数据库
    participant RELAY as Outbox Relay（同服务内定时线程，1s 周期）
    participant MQ as RabbitMQ
    participant CON as 下游消费者

    SVC->>DB: BEGIN
    SVC->>DB: 写业务表（如 order.status→SHIPPED）
    SVC->>DB: 写 outbox_events(event_id, PENDING, occurred_at=now)
    SVC->>DB: COMMIT  ← 业务变更与事件原子提交（禁止：业务成功后再单独发 MQ）
    loop 每 1s 轮询
        RELAY->>DB: SELECT ... WHERE status='PENDING' AND (next_retry_at IS NULL OR next_retry_at<=now)
                     FOR UPDATE SKIP LOCKED（批量）
        RELAY->>MQ: publish（publisher confirm：阻塞等待 broker 确认；mandatory=True）
        MQ-->>RELAY: ack（已确认路由）
        RELAY->>DB: 同事务 UPDATE status='SENT'（成功后才标记）
    end
    MQ->>CON: deliver 事件
    CON->>CON: 幂等检查（event_id）+ 执行业务 + ack（见 §5）
```

### 4.3 可靠性保障

| 风险 | 保障 |
|---|---|
| 业务提交但事件未发布（进程崩溃） | outbox 与业务同事务；relay 重启后继续轮询 PENDING |
| 发布时 broker 不可用 / nack / 未路由 | relay 重试：`retry_count++`，指数退避（base 2s，cap 300s，`max_retries=5`）→ 终态 FAILED（告警/对账人工处置）；运维可恢复 PENDING 重投（见 §7.2） |
| 发布成功但 ack 丢失 | confirm 模式：ack 超时视为未发布 → 重试 → **事件可能重复** → 消费端幂等兜底（at-least-once） |
| 多 relay 实例竞争 | `FOR UPDATE SKIP LOCKED` 防双发（同一行同一时刻仅一个 relay 处理） |
| 消费失败 | manual ack：requeue 有限重试 → 超限进 DLQ（见 §5） |

> **Outbox 重试**：relay 对 FAILED 行不自动重投（有界重试后终态）；运维/对账将 FAILED 行
> UPDATE 为 PENDING（retry_count=0, next_retry_at=NULL）后，relay 下轮自动重投 —— 已由 e2e 验证。

---

## 五、可靠消费机制（C-8 实现）

### 5.1 消费流程

```
RabbitMQConsumer（每服务独立连接 + 消费线程）：
 1. 声明队列（durable）+ DLQ（<queue>.dlq）+ basic_qos(prefetch)
 2. basic_consume → _on_message（手动 ack）
 3. 消息处理（§3.3）：幂等检查 → handler → 成功 mark_processed + ack
```

### 5.2 失败重试与死信（有界重试，不无限循环）

| 环节 | 行为 |
|---|---|
| 处理失败 | `logger.exception` → 内存 `_retry_counts[event_id]++` → 指数退避（`base_delay * 2^retry`，cap `max_delay`）→ `basic_nack(requeue=True)`（消息留在 broker，进程崩溃不丢） |
| 达到 `max_retries`（默认 3） | 发布到 `<queue>.dlq`（保留原始消息体）+ ack 原消息（不再 requeue） |
| DLQ 头 | `x-retry-count`（超限=已达 max_retries；直接死信=0）、`x-dlq-reason`（如 `max-retries(业务异常)` / `invalid-json` / `missing-id`） |
| 直接死信 | 消息体非法 JSON / 缺 event_id 或 trace_id → 不经重试直接进 DLQ |
| 重试计数 | 消费端内存按 event_id 计数（broker requeue 保留 headers，x-retry-count 不会自动递增）；进程重启计数归零 → 允许重新完整重试（有界，非无限）；成功/幂等命中时清除 |
| 重复消息 | 同 event_id 已成功（Redis 幂等键）→ 直接 ack 跳过 |

**一致性保证**：at-least-once（消费成功标记 + ack 顺序保证：先 mark_processed 后 ack；
若 ack 前崩溃 → 重投 → 幂等键已存在 → 跳过，不重复执行）。

---

## 六、支付状态机与回调一致性（F05）

### 6.1 支付状态机

```mermaid
stateDiagram-v2
    [*] --> PENDING : 发起支付
    PENDING --> SUCCESS : 模拟支付成功（可指定）
    PENDING --> FAILED : 模拟支付失败（可指定，订单保持待支付可重试）
    SUCCESS --> REFUNDED : 售后退款（幂等，after_sale_no 键）
    FAILED --> [*]
    REFUNDED --> [*]
```

### 6.2 回调链路一致性

```
payment-service 回调入口
  ├─ 1. 验签（HMAC-SHA256，canonical：payment_no|trade_no|amount|result|timestamp）
  ├─ 2. 幂等：payment_no 已 SUCCESS → 直接返回成功（重复回调）
  ├─ 3. 本地事务：payment → SUCCESS + outbox(PaymentSucceeded, aggregate_id=payment_no)
  ├─ 4. 主链路：同步 REST → order notify-payment（幂等键 payment_no）
  │     ├─ 成功 → 订单 PENDING_PAYMENT→PENDING_SHIPMENT（状态机守卫，幂等）
  │     └─ 失败 → 依赖 PaymentSucceeded 事件兜底（order-service 消费，最终一致）
  └─ 5. 返回回调成功（无论 4 是否同步成功，3 已落库保证不丢）
```

**支付成功但订单状态未更新（面试考察点）**：由 PaymentSucceeded 事件消费（order-service
`process_payment_succeeded`：PENDING_PAYMENT→PENDING_SHIPMENT，重复事件状态机幂等）+ 对账任务兜底修复。

---

## 七、售后状态机与退款一致性（F09）

### 7.1 售后状态机

```mermaid
stateDiagram-v2
    [*] --> PENDING_REVIEW : 申请售后（校验订单归属/状态）
    PENDING_REVIEW --> REVIEW_REJECTED : 商家拒绝（终态）
    PENDING_REVIEW --> REVIEW_PASSED : 商家同意
    REVIEW_PASSED --> RETURN_SHIPPED : 填写退货物流（仅退货退款）
    REVIEW_PASSED --> REFUNDING : 仅退款直接进入退款
    RETURN_SHIPPED --> REFUNDING : 商家确认收到退货
    REFUNDING --> COMPLETED : 退款完成（幂等）
    COMPLETED --> [*]
    REVIEW_REJECTED --> [*]
```

### 7.2 退款链路一致性

```
退款执行（_execute_refund，各步骤幂等，失败可安全重试）：
  1. 状态守卫：仅允许 REVIEW_PASSED（仅退款 REFUND_ONLY）/ RETURN_SHIPPED（退货退款 RETURN_REFUND）/ REFUNDING 推进
  2. 同步 REST → order enter-refunding（幂等：状态机 REFUNDING 守卫）→ 本地 REFUNDING
  3. 同步 REST → payment refund（幂等：payment_refunds.after_sale_no 唯一）→ payment 本地事务：
     payment_refunds（SUCCESS）+ payments 累计 refunded_amount → REFUNDED
  4. 本地事务：状态 → COMPLETED + 同事务写**双 outbox 事件**（relay 直连队列无法 fan-out，一事件一行）：
     ├─ RefundCompleted → refund.completed → order-service 消费：订单 REFUNDING→CLOSED（终态，状态机幂等）
     └─ after_sale.inventory_refund → inventory-service 消费：库存回补（幂等）
          REFUND_ONLY：release（locked→available，biz_no=order_no，复用取消链路）
          RETURN_REFUND：refund（sold→available，biz_no=after_sale_no）
```

**退款重试**：after-sale 调度器周期扫描 REFUNDING 及 REVIEW_PASSED（仅 REFUND_ONLY）且超时 300s 未推进的单，
自动重试退款；手动端点 `POST /api/v1/internal/after-sales/refund-retry` 立即重试。等待买家操作的状态永不自动推进。

**一致性要点**：退款执行（payment）与状态收敛（order/inventory）分离；每个环节幂等，任意失败可重试收敛，
最终一致。订单状态只有 order-service 可写；库存字段只有 inventory-service 可写。

---

## 八、补偿与对账兜底

### 8.1 同步补偿

| 场景 | 补偿 |
|---|---|
| 下单：occupy 成功 → 订单落库失败 | 同步 release（幂等键复用，写 InventoryReleased） |
| 发货：logistics 创建失败 | 订单保持 PENDING_SHIPMENT，商家可重试（物流单幂等） |
| 支付通知 order 失败 | PaymentSucceeded 事件兜底重试 |

### 8.2 对账任务（每日，可选加分）

| 对账项 | 不一致判定 | 处置 |
|---|---|---|
| 支付-订单 | payment=SUCCESS 且订单 24h 未到 PENDING_SHIPMENT | 触发 notify 重试 |
| 库存-订单 | 订单取消/完成但库存未释放/未确认（locked 滞留） | 自动补操作 / 告警 |
| outbox | FAILED 滞留超时 | 告警人工处置；恢复 PENDING 后 relay 自动重投 |
| 售后-支付 | after_sale=COMPLETED 但 payment 未 REFUNDED | 告警 |

---

## 九、禁止事项（总规则红线）

1. ❌ 不使用分布式事务框架（Seata/2PC/TCC 等）——本地事务 + Outbox + 补偿；
2. ❌ 禁止「业务成功后再单独发送 MQ」——业务数据与 outbox_events 必须同一事务提交；
3. ❌ Redis 不得作为库存最终一致性依据（只读缓存 / 锁 / 幂等加速）；
4. ❌ 禁止跨服务直接访问数据库（服务间仅 REST + RabbitMQ）；
5. ❌ 禁止直接 UPDATE 订单/支付/售后状态字段（必须走状态机 + status_log）；
6. ❌ 消费端不得无限重试（必须 max_retries + DLQ）；
7. ❌ 普通 BUYER/MERCHANT 不得触发/伪造系统事件（system:mq 仅 ROLE_SYSTEM）。

---

## 十、核心一致性时序总览

```mermaid
flowchart LR
    subgraph Sync["同步主链路（幂等键）"]
        A["下单 F01/F02/F03<br/>occupy 原子扣减"] --> B["取消 F04/F08<br/>release + InventoryReleased"]
        B --> C["支付回调 F05<br/>notify-payment"]
        C --> D["发货 F06<br/>logistics create + OrderShipped"]
    end
    subgraph Async["异步收敛（Outbox + MQ）"]
        D --> E["OrderShipped → inventory<br/>RESERVED→CONFIRMED（locked→sold）"]
        F["退款 F09<br/>payment refund 幂等"] --> G["双事件（同事务两行）<br/>RefundCompleted / after_sale.inventory_refund"]
        G --> H["refund.completed → order CLOSED"]
        G --> I["inventory 回补（release/refund）"]
    end
```

# 轻量微服务架构设计（Architecture）

> 依据：docs/需求矩阵-requirements-matrix.md（需求→功能→API→数据表→测试映射）
> 配套文档：订单流程-order-flow.md / 库存流程-inventory-flow.md / 一致性-consistency.md / 角色API矩阵-role-api-matrix.md
> 阶段18 审计：本设计已全部实现，并已与实际代码核对一致（服务划分/端口/RabbitMQ 队列/Docker Compose 均相符）。
> 与原设计的两处实现差异已更新：①网关无登录签发接口（token 服务端签发，无注册/登录 HTTP 接口）；②服务间同步调用不再使用 service_token（实际以 SYSTEM 角色 JWT + require_permission(roles=["SYSTEM"]) 鉴权），见 docs/假设差异-assumptions.md A1。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、架构总览

```
┌───────────────────────── 客户端（curl / Postman / 前端） ─────────────────────────┐
│                                                                                  │
│                         HTTP (JWT: user / service)                                │
└────────────────────────────────────┬─────────────────────────────────────────────┘
                                     ▼
                        ┌──────────────────────┐
                        │       gateway        │  :8000
                        │  认证透传 / 反向代理   │  （RBAC 五表：user/role/permission/user_role/role_permission）
                        │  路由转发 / 请求ID     │  （实际无登录签发接口：token 服务端签发）
                        └─────────┬────────────┘
              ┌───────────────────┼───────────────────┬───────────────┐
              ▼                   ▼                   ▼               ▼
┌───────────────┐   ┌──────────────────┐   ┌───────────────┐  ┌───────────────┐
│product-service│   │  order-service   │   │payment-service│  │after-sale-    │
│     :8001     │   │      :8003       │   │    :8004      │  │service  :8006 │
└───────────────┘   └────────┬─────────┘   └───────────────┘  └───────────────┘
        │                    │              ▲                        │
        │   ┌────────────────┘              │ 同步 REST (SYSTEM JWT)  │
        │   ▼                              ─┘                        ▼
┌───────────────┐   ┌──────────────────┐                     ┌───────────────┐
│inventory-     │   │ logistics-service│                     │               │
│service  :8002 │   │      :8005       │                     │               │
└───────────────┘   └──────────────────┘                     └───────────────┘
        │                    │
┌───────┴─────────────┐ ┌────┴──────┐
│ MySQL 8.x（独立 schema）│ │  RabbitMQ │  各业务服务 Outbox relay 发布事件
│ Redis 7（缓存/锁）     │ │ (事件总线) │  消费者 manual ack + 幂等
└─────────────────────┘ └───────────┘
```

```mermaid
graph TB
    subgraph Clients["客户端层"]
        U[买家/商家用户<br/>curl / Postman]
        T[定时任务容器<br/>超时取消 / 自动确认收货]
    end

    subgraph Edge["网关层"]
        GW["gateway :8000<br/>JWT 验签 / RBAC 权限校验<br/>路由转发 / 登录签发"]
    end

    subgraph Services["业务服务层（每服务独立库 + 独立 Alembic 迁移）"]
        PS["product-service :8001<br/>category / spu / sku"]
        IS["inventory-service :8002<br/>inventory / inventory_log"]
        OS["order-service :8003<br/>order / order_item / order_status_log<br/>outbox_events"]
        PYS["payment-service :8004<br/>payment / outbox_events"]
        LS["logistics-service :8005<br/>logistics_shipment"]
        AS["after-sale-service :8006<br/>after_sale / after_sale_log<br/>outbox_events"]
    end

    subgraph Infra["基础设施"]
        MYSQL[("MySQL 8.x<br/>7 个独立 schema")]
        REDIS[("Redis 7<br/>读缓存 / 分布式锁 / 幂等辅助")]
        MQ[("RabbitMQ<br/>事件总线 / 延迟队列")]
    end

    U -->|"HTTP + JWT(user)"| GW
    T -->|"HTTP + service_token"| OS

    GW -->|路由| PS
    GW -->|路由| OS
    GW -->|路由| PYS
    GW -->|路由| AS
    GW -->|路由| IS
    GW -->|路由| LS

    OS -->|"REST 校验商品"| PS
    OS -->|"REST occupy/release(幂等)"| IS
    OS -->|"REST 创建物流单(幂等)"| LS
    PYS -->|"REST notify-payment(幂等)"| OS
    AS -->|"REST 订单进入退款中(幂等)"| OS
    AS -->|"REST 执行退款(幂等)"| PYS

    PS -.-> MYSQL
    IS -.-> MYSQL
    OS -.-> MYSQL
    PYS -.-> MYSQL
    LS -.-> MYSQL
    AS -.-> MYSQL

    PS -.->|"商品详情缓存"| REDIS
    IS -.->|"库存读缓存 / 锁"| REDIS
    OS -.->|"锁 / 幂等辅助"| REDIS

    OS -.->|"Outbox relay 发布"| MQ
    PYS -.->|"Outbox relay 发布"| MQ
    AS -.->|"Outbox relay 发布"| MQ
    MQ -.->|"消费确认+幂等"| OS
    MQ -.->|"消费确认+幂等"| IS
    MQ -.->|"消费确认+幂等"| PYS
    MQ -.->|"消费确认+幂等"| AS
```

> 完整 Mermaid 图汇总见 [architecture.mmd](architecture.mmd)（可用 mermaid-cli / VSCode Mermaid 插件渲染）。

---

## 二、服务职责与边界

### 2.1 服务职责

| 服务 | 端口 | 业务边界 | 核心职责 |
|---|---|---|---|
| **gateway** | 8000 | 认证鉴权与路由 | 登录签发 JWT；验签；权限校验（permission 端点映射表）；路由转发；`/internal/**` 仅放行 service_token |
| **product-service** | 8001 | 商品域 | SPU/SKU/Category 管理；创建、上下架、查询、详情；为订单提供商品校验 |
| **inventory-service** | 8002 | 库存域 | 三库存字段（available/locked/sold）；预占/释放/确认/盘点；库存流水（inventory_log）；原子扣减 |
| **order-service** | 8003 | 订单域 | 订单生命周期（创建/查询/取消/确认收货/超时取消/自动确认收货/退款状态迁移 REFUNDING→CLOSED）；订单状态机；状态流转日志；定时任务 |
| **payment-service** | 8004 | 支付域（模拟） | 发起支付（可指定结果）；回调验签+幂等；支付状态查询；执行退款（幂等） |
| **logistics-service** | 8005 | 物流域 | 物流单创建（发货）/查询；物流状态记录 |
| **after-sale-service** | 8006 | 售后域 | 申请/审核/退货物流/确认收货并退款/查询；售后状态机；退款幂等协调 |

### 2.2 服务边界规则

1. **数据边界**：每个服务拥有独立数据库 schema，禁止跨服务直接访问数据库（含跨库 JOIN、跨库事务）。
2. **通信边界**：服务间仅通过 REST API（service_token）+ RabbitMQ Event 通信。
3. **业务边界**：状态机归属各自域——订单状态由 order-service 独占变更；库存字段由 inventory-service 独占变更；支付状态由 payment-service 独占变更；售后状态由 after-sale-service 独占变更。任何服务不得直接改其他服务的状态。
4. **角色边界**：对外 API 权限校验在 gateway；数据隔离过滤在各业务服务 Repository 层（见 数据隔离-data-isolation.md）。
5. **不新增服务**：不建独立认证中心（RBAC 五表在 gateway 库）、不建独立调度中心（定时任务内嵌 order-service）、不建独立通知服务。

---

## 三、服务间调用关系

### 3.1 REST API 调用矩阵（同步，service_token + 幂等键）

| 调用方 | 目标服务 | 端点 | 语义 | 幂等键 |
|---|---|---|---|---|
| order-service | product-service | `GET /internal/products/{sku_id}/check` | 下单校验商品状态与价格 | —（只读） |
| order-service | inventory-service | `POST /internal/inventory/{sku_id}/occupy` | 库存预占（下单） | order_no + sku_id |
| order-service | inventory-service | `POST /internal/inventory/{sku_id}/release` | 库存释放（取消/超时/落库失败补偿） | order_no + sku_id + 操作 |
| order-service | inventory-service | `POST /internal/inventory/{sku_id}/confirm` | 扣减确认（发货后，异步兜底也可） | order_no + sku_id |
| order-service | logistics-service | `POST /internal/logistics/shipments` | 创建物流单（发货） | order_no |
| payment-service | order-service | `POST /internal/orders/notify-payment` | 支付成功通知订单（回调主链路同步调用，失败走 outbox 兜底） | payment_no |
| after-sale-service | order-service | `POST /internal/orders/{order_no}/refunding` | 退款前置：订单 → REFUNDING（SYSTEM，退款执行时调用） | order_no（状态机幂等） |
| after-sale-service | payment-service | `POST /internal/payments/refund` | 执行退款（仅退款/退货退款） | after_sale_no |
| 定时任务（order 内部） | order-service | `POST /internal/orders/cancel-expired` | 批量超时取消 | Redis 锁防重入 |
| 定时任务（order 内部） | order-service | `POST /internal/orders/auto-confirm` | 自动确认收货 | Redis 锁防重入 |

> 内部端点统一前缀 `/internal/**`，仅接受 `token_type=service` 的 service_token；不经过 gateway 路由（服务间直连），幂等键保证重试安全。

### 3.2 RabbitMQ 事件矩阵（Outbox 可靠发布，C-8 六事件）

| 事件（routing_key=队列名） | 生产者（本地事务+Outbox 同事务） | 消费者 | 触发场景 | 消费动作 |
|---|---|---|---|---|
| `OrderCreated` → `order.created` | order-service | 无（事件溯源/扩展位） | 下单成功 | — |
| `OrderCancelled` → `order.cancelled` | order-service | 无（事件溯源/扩展位） | 取消/超时取消 | — |
| `PaymentSucceeded` → `payment.succeeded` | payment-service | **order-service** | 支付回调成功 | 订单 PENDING_PAYMENT→PENDING_SHIPMENT（状态机，幂等） |
| `OrderShipped` → `order.shipped` | order-service | **inventory-service** | 发货成功 | 库存确认：RESERVED→CONFIRMED、locked→sold（幂等） |
| `InventoryReleased` → `inventory.released` | inventory-service | 无（对账/扩展位） | 取消/超时/仅退款释放预占 | — |
| `RefundCompleted` → `refund.completed` | after-sale-service | **order-service** | 退款完成 | 订单 REFUNDING→CLOSED（状态机，幂等） |
| `after_sale.inventory_refund`（内部） | after-sale-service | inventory-service | 退款完成（与 RefundCompleted 同事务双行） | 库存回补：REFUND_ONLY release / RETURN_REFUND refund（幂等） |

**消息信封**（每条事件消息必须携带，缺失校验拒绝发布）：`event_id`（UUID，消费幂等键）、
`event_type`、`aggregate_type`、`aggregate_id`（OrderShipped 等→order_no；PaymentSucceeded→payment_no；
RefundCompleted→after_sale_no）、`trace_id`（继承请求 X-Request-ID，消费端续链）、`occurred_at`（=outbox created_at）、`payload`。

**设计原则**：

- 用户可感知结果的写操作（下单预占 F01-F03、取消释放 F04、支付通知 F05、发货建单 F06、退款 F09）采用**同步 REST + 幂等键**，失败时由调用方 outbox 事件兜底重试；
- 纯后台最终一致操作（发货后库存确认、退款完成后的订单状态与库存回补）采用 **Outbox + RabbitMQ 异步事件**；
- 事件至少一次投递（at-least-once），消费端按 event_id 幂等去重（Redis 键成功后写 + 业务状态机/唯一约束兜底，见 一致性-consistency.md）；
- MQ 消费者属于 SYSTEM 内部能力（`system:mq` 权限），普通 BUYER/MERCHANT 不能伪造系统事件。

---

## 四、数据库边界（独立 schema）

| 服务 | schema（MySQL 单实例多库） | 数据表 |
|---|---|---|
| gateway | `gateway_db` | user、role、permission、user_role、role_permission |
| product-service | `product_db` | category、spu、sku |
| inventory-service | `inventory_db` | inventory、inventory_log、outbox_events（C-8：InventoryReleased 同事务写入） |
| order-service | `order_db` | order、order_item、order_status_log、outbox_events |
| payment-service | `payment_db` | payment、payment_refunds、outbox_events |
| logistics-service | `logistics_db` | logistics_shipment |
| after-sale-service | `after_sale_db` | after_sale、after_sale_log、outbox_events |

- 每个 schema 独立 Alembic 迁移（阶段4实现），独立初始化脚本。
- **禁止**：跨库 JOIN、跨库事务、服务 A 直连服务 B 的库。
- **MySQL 为最终数据源**：库存一致性、订单状态、支付状态均以 MySQL 为准；Redis 仅作读缓存与锁。

---

## 五、Redis 使用边界

| 用途 | Key 设计 | 说明 | 是否一致性依据 |
|---|---|---|---|
| 库存查询读缓存 | `inv:{sku_id}` → {available, locked, sold} | 库存查询优先走缓存；写操作（occupy/release/confirm/adjust）后**删除/失效**对应 key | ❌ 仅读缓存 |
| 商品详情缓存 | `prod:{spu_id}` | 热点商品详情缓存 | ❌ |
| 分布式锁 | `lock:order:{order_no}`（支付通知）、`lock:job:cancel-expired`（定时任务） | SETNX + TTL，防止并发重复处理/重复执行 | 辅助（正确性由 DB 状态机兜底） |
| 幂等辅助 | `idem:{biz_key}` | 快速幂等判断（可选），最终以 DB 唯一约束为准 | ❌ 辅助 |

**红线**：

1. 库存扣减**必须**走 MySQL 原子 UPDATE（`available >= qty` 条件），Redis 预扣减仅可作为可选的性能加速，**不得作为最终一致性依据**（需求 7.2、阶段0 规则）。
2. Redis 故障不影响正确性：缓存击穿走 DB，锁失败走 DB 状态机守卫兜底。

---

## 六、幂等机制（总纲）

三类幂等保障，详见 [一致性-consistency.md](一致性-consistency.md)：

1. **状态机守卫幂等**：订单/支付/售后状态迁移只允许合法迁移，重复操作命中守卫直接返回已处理结果。
2. **DB 唯一约束幂等**：inventory_log 业务键唯一、outbox_events.event_id 唯一、payment 单号唯一、payment_refunds.after_sale_no 唯一。
3. **请求幂等键**：创建订单 client_request_id、库存操作业务键（order_no+sku+op）、退款 after_sale_no。
4. **事件消费幂等（C-8）**：Redis `<service>:consumed:{event_id}`（处理后写入，TTL 24h）+ 业务状态机/唯一约束兜底。

| 接口 | 幂等键 | 机制 |
|---|---|---|
| 创建订单 | client_request_id | 唯一约束 + 状态判断 |
| 库存 occupy/release/confirm | order_no + sku_id + 操作 | inventory_log 唯一键 |
| 支付回调 | payment_no | payment 状态 + 唯一约束 |
| 支付通知订单 | payment_no | 订单状态机守卫 |
| 取消/确认收货 | order_no | 状态机守卫 |
| 超时取消 | order_no | 状态机守卫 + Redis 锁 |
| 退款 | after_sale_no | payment_refunds 唯一 + 支付/售后状态机 |
| 事件消费 | event_id（Redis `<service>:consumed:{event_id}`） | Redis 键 + 状态机/唯一约束兜底（at-least-once） |

---

## 七、Outbox 机制（可靠发布）

**场景**：本地业务事务与"发事件"必须原子——业务表写入成功但消息发布失败会导致下游永远感知不到变更。

**机制**（每服务：order / payment / after-sale 三张 outbox 表）：

```mermaid
flowchart LR
    A[业务操作<br/>本地事务] --> B[(业务表)]
    A --> C[(outbox_events<br/>同一事务写入)]
    C --> D[Outbox relay 定时任务<br/>轮询 PENDING]
    D --> E{发布到 RabbitMQ<br/>publisher confirm}
    E -->|ack| F[标记 SENT]
    E -->|nack/超时| G[retry_count++<br/>指数退避重试]
```

| 字段 | 说明 |
|---|---|
| event_id（唯一） | 事件 ID（UUID），幂等消费的判重键 |
| aggregate_type / aggregate_id | 聚合标识（如 order / order_no） |
| event_type | 事件类型（见 3.2 矩阵） |
| payload（JSON） | 事件体（含幂等键） |
| status | PENDING / SENT / FAILED |
| retry_count / next_retry_at | 重试计数与下次重试时间（指数退避，封顶） |

**可靠性保障**：

1. 业务表 + outbox 同事务写入 → 不丢事件；
2. relay 轮询发布，publisher confirm 确认后才置 SENT → 不假发；
3. 发布失败指数退避重试，长期失败人工告警；
4. 消费端 manual ack + 幂等消费（见 一致性-consistency.md）→ 事件不重不丢。

---

## 八、异常补偿机制

| 异常场景 | 补偿动作 | 兜底 |
|---|---|---|
| 下单：occupy 成功但订单落库失败 | 同步调用 inventory release（幂等） | 补偿失败 → 库存侧滞留预占由对账任务发现并人工/自动释放 |
| 下单：occupy 失败（库存不足 F02） | 不落订单，返回明确错误 | — |
| 支付回调：order notify 失败 | payment outbox 事件兜底重试 | 对账任务检查"已支付未待发货"订单 |
| 发货：logistics create 失败 | 订单保持 PENDING_SHIPMENT，返回错误，商家可重试（幂等） | 重试自动收敛 |
| 发货后：库存 confirm 事件失败 | MQ 重试（幂等） | 对账任务核对 locked 滞留 |
| 退款：order /refunding 调用失败 | 仅退款停在 REVIEW_PASSED / 退货退款停在 RETURN_SHIPPED，不推进 | 调度器（300s 超时）+ 手动端点 _execute_refund 重试 |
| 退款：payment refund 调用失败 | 售后状态 → REFUNDING，重试；重试仍失败标记异常并告警 | 调度器（300s 超时）+ 手动端点 _execute_refund 重试 + 对账任务 |
| 定时任务（超时取消/自动确认） | Redis 锁单实例执行；每单状态机守卫 | 幂等重入安全 |

**对账任务（可选加分）**：每日扫描 `payment SUCCESS 但 order 非 PENDING_SHIPMENT`、`inventory locked 滞留超时`、`outbox FAILED 滞留`，输出告警清单。

---

## 九、状态机总览

| 状态机 | 归属服务 | 详情文档 |
|---|---|---|
| 订单状态机（7 态） | order-service | [订单流程-order-flow.md](订单流程-order-flow.md) 第一节 |
| 库存操作流（5 操作） | inventory-service | [库存流程-inventory-flow.md](库存流程-inventory-flow.md) 第二节 |
| 支付状态机（4 态） | payment-service | [一致性-consistency.md](一致性-consistency.md) 第五节 |
| 售后状态机（6 态） | after-sale-service | [一致性-consistency.md](一致性-consistency.md) 第六节 |

共同约束：状态迁移由 Domain 层校验、Application 编排、status_log 记录（时间/操作人/备注）；**禁止任何代码直接 UPDATE 状态字段**（阶段0 规则）。

---

## 十、F01–F10 架构落地

| 验收 | 主链路（服务→服务） | 通信方式 | 架构保障 |
|---|---|---|---|
| **F01 创建订单** | BUYER→gateway→order→product 校验→inventory occupy→order 落库 | REST 同步 | 原子预占；client_request_id 幂等；落库失败补偿 release |
| **F02 库存不足** | order→inventory occupy | REST 同步 | 原子 UPDATE `available>=qty` 失败→明确错误、无残留、inventory_log 记录失败尝试 |
| **F03 并发下单** | 多 BUYER 并发 occupy 同一 SKU | REST 同步 | MySQL 原子扣减 + inventory_log 唯一键，无超卖（并发测试见 inventory-flow） |
| **F04 取消订单** | order 状态机→inventory release | REST 同步 | 状态机守卫（仅 PENDING_PAYMENT）+ 幂等 release + status_log |
| **F05 支付回调** | payment 回调→验签→幂等→order notify-payment | REST 同步 + outbox 兜底 | payment_no 幂等；订单状态机守卫；回调签名 |
| **F06 订单发货** | order ship→logistics create→order→SHIPPED→事件→inventory confirm | REST + MQ | 物流单幂等；confirm 幂等；状态机守卫 |
| **F07 确认收货** | order 状态机 | 本地事务 | SHIPPED→COMPLETED 守卫 + status_log |
| **F08 超时取消** | 定时任务→order cancel-expired→release | service_token REST | Redis 锁防重入；状态机守卫；幂等 release；30 分钟从创建起算 |
| **F09 售后退款** | after-sale 申请→审核→order /refunding→payment refund→双事件（RefundCompleted / after_sale.inventory_refund）→order CLOSED + inventory 回补 | REST + MQ | 退款幂等（after_sale_no）；/refunding 与事件消费幂等；按售后类型回补（release/refund） |
| **F10 订单查询** | gateway→order | REST | 数据隔离过滤（buyer_id/merchant_id）；分页 + 状态索引 |

每项验收对应「单元测试 + 集成测试 + 并发测试」映射详见 需求矩阵-requirements-matrix.md 第三、十章。

---

## 十一、技术选型说明

| 组件 | 选型 | 理由 |
|---|---|---|
| 语言/框架 | Python 3.12 + FastAPI + Pydantic v2 | 面试题允许四选一；FastAPI 自带 OpenAPI/Swagger（交付物要求），Pydantic v2 校验模型清晰 |
| ORM/迁移 | SQLAlchemy 2.x + Alembic | SQLAlchemy 2 类型化 Query；Alembic 按 schema 独立迁移 |
| 数据库 | MySQL 8.x | 原子 UPDATE 语义满足防超卖；单实例多 schema 支撑轻量微服务 |
| 缓存 | Redis 7 | 库存读缓存、分布式锁、幂等辅助（读缓存不承担一致性责任） |
| 消息 | RabbitMQ | 事件总线 + 延迟队列（超时取消）；publisher confirm + manual ack 支持可靠发布/消费 |
| 容器 | Docker Compose | 一键启动 7 服务 + MySQL + Redis + RabbitMQ（阶段16） |
| 测试 | pytest + httpx + Testcontainers（或测试库） | 单元/集成/并发（F03）测试 |
| API 文档 | OpenAPI/Swagger | gateway 与各服务自动生成 |

**演进说明**（需求文档 12.3 面试考察点）：单表百万级靠索引设计满足（F10）；日单量增长到 100 万时——引入 Redis 预扣减降低 MySQL 压力、订单分库分表（buyer_id 路由）、库存热点分片、Outbox 事件驱动异步化改造下单链路；本阶段不实现（总规则禁止超范围设计）。

---

*架构设计完毕。订单/库存/一致性细节见配套三份流程文档。*

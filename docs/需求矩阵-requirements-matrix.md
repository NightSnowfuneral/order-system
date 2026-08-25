# 电商订单履约系统 — 需求分析与验收矩阵

> 文档版本：v1.0
> 来源：`订单/内部文件/电商订单履约系统 - 面试考题需求文档.docx`（v1.0）
> 阶段：阶段1 需求分析与验收矩阵（本阶段不编写业务代码）
> 阶段18 审计：全部 P0 需求（F01-F10）已实现并通过验收（10/10，27/27 用例）；C-7/C-8 一致性已实现验证。需求→功能→API→数据表→测试映射保持有效。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、需求来源与文档边界

本矩阵严格以《电商订单履约系统 - 面试考题需求文档》为唯一业务需求来源，不引入需求文档未要求的业务（无优惠券、积分、会员、营销、推荐、搜索、ES、ClickHouse、K8s、Service Mesh、分布式事务框架、复杂 DDD 框架）。

需求文档第十三章要求：简化假设与需求歧义必须记录在设计文档中，本矩阵统一收录（见第十二、十三章）。

---

## 二、P0 / P1 / P2 功能清单

### 2.1 按需求文档标注的优先级

| 优先级 | 功能 | 说明（需求文档 5.3.3） |
|---|---|---|
| P0 | 创建订单 | 校验商品状态和库存，扣减库存 |
| P0 | 订单列表 | 按状态、时间范围分页查询（买家/商家视角） |
| P0 | 订单详情 | 完整信息，含明细、状态流转记录 |
| P0 | 取消订单 | 待支付状态可取消，释放库存 |
| P0 | 订单支付 | 模拟支付接口，成功后更新订单状态 |
| P0 | 订单发货 | 商家填写物流单号，状态变更为待签收 |
| P1 | 确认收货 | 买家确认收货，状态变为已完成 |
| P1 | 超时自动取消 | 待支付超 30 分钟自动取消并释放库存 |
| P1 | 订单状态流转记录 | 每次变更的时间、操作人、备注 |
| P2 | 自动确认收货 | 发货后超 7 天未确认，系统自动确认收货 |

### 2.2 需求文档功能清单中的其他模块（均为必须实现，优先级等同 P0 主体）

| 模块 | 功能 | 说明 |
|---|---|---|
| 商品与 SKU（5.1） | 商品创建 | 创建 SPU，关联多个 SKU，销售属性，SKU 独立维护价格与库存 |
| 商品与 SKU（5.1） | 商品上下架 | 控制商品是否可被购买 |
| 商品与 SKU（5.1） | 商品查询 | 按分类、关键词、状态分页查询 |
| 商品与 SKU（5.1） | 商品详情 | 查看 SPU 及关联 SKU 信息 |
| 库存（5.2） | 库存查询 | 查询 SKU 的 available / locked / sold |
| 库存（5.2） | 库存扣减（预占） | 下单时扣减可售库存、增加锁定库存 |
| 库存（5.2） | 库存释放 | 订单取消/超时未支付，回补可售库存 |
| 库存（5.2） | 扣减确认 | 发货时锁定转已售 |
| 库存（5.2） | 库存盘点 | 管理员手动调整，记录操作日志 |
| 支付（5.4） | 发起支付 | 传入订单号与支付方式（微信/支付宝/银行卡），可指定结果便于测试 |
| 支付（5.4） | 支付回调 | 支付成功后回调订单系统，需验签 |
| 支付（5.4） | 支付状态查询 | 查询支付状态 |
| 售后（5.5） | 仅退款 | 订单待发货，全额退款（=订单总额），释放锁定库存 |
| 售后（5.5） | 退货退款 | 订单待签收/已完成，按 order_item 明细部分退货，已售回补 |
| 售后（5.5） | 申请售后 | 买家选类型、填原因、传凭证（可选） |
| 售后（5.5） | 商家审核 | 商家同意或拒绝（拒绝为终态） |
| 售后（5.5） | 退货物流 | 退货退款审核通过后买家填写物流单号 |
| 售后（5.5） | 商家确认收货 | 商家确认收到退货（退货退款），触发退款 |
| 售后（5.5） | 退款 | 退款执行（幂等，payment_refunds.after_sale_no 唯一） |
| 售后（5.5） | 库存回补 | 退款完成后回补库存（仅退款释放锁定 / 退货退款已售回补，幂等） |
| 售后（5.5） | 售后查询 | 售后单详情与列表（买家看自己、商家看本商户） |
| 安全（7.3） | 身份认证 | 接口需要简单 Token 机制 |
| 安全（7.3） | 敏感数据脱敏 | 如手机号 |

### 2.3 加分项（非必须，视进度实现）

| 加分项 | 来源 | 分值 |
|---|---|---|
| 数据统计接口（每日订单量/销售额、各状态订单数、商品销量 Top N） | 需求文档 5.6 | 加分 |
| RabbitMQ 异步处理（订单超时取消、异步通知） | 需求文档 8.2/11.5 | +3 |
| Redis 缓存与分布式锁（库存预扣减、分布式锁） | 需求文档 8.2/11.5 | +3 |
| Docker + docker-compose 一键启动 | 需求文档 8.2/9.2 | 加分交付 |
| 压测报告与性能分析 | 需求文档 9.2/11.5 | +2 |
| 可访问的线上 Demo | 需求文档 9.2/11.5 | +2 |

> 注：RabbitMQ、Redis、Docker Compose 已被项目总规则列为**必须技术栈**，仅"数据统计接口、压测报告、线上 Demo"为可选加分项。

---

## 三、F01–F10 验收矩阵

| 编号 | 验收项 | 预期结果（需求文档第十章） | 对应功能 | 涉及服务 | 涉及数据表 | 测试类型 |
|---|---|---|---|---|---|---|
| F01 | 创建订单 | 商品存在且库存充足时，订单创建成功，库存扣减正确 | 创建订单（P0） | order、product、inventory | order、order_item、order_status_log、inventory、inventory_log | 单元 + 集成 |
| F02 | 库存不足 | 库存不足时下单失败并返回明确错误，库存不变 | 创建订单、库存扣减（P0） | order、inventory | inventory、inventory_log | 单元 + 集成 |
| F03 | 并发下单 | 多用户同时购买同一 SKU，不出现超卖 | 库存扣减并发安全（P0） | order、inventory | inventory、inventory_log | 并发集成测试 |
| F04 | 取消订单 | 待支付订单取消后，库存正确回补 | 取消订单（P0） | order、inventory | order、order_status_log、inventory、inventory_log | 单元 + 集成 |
| F05 | 支付成功 | 支付回调后订单状态变为待发货，回调幂等 | 订单支付、支付回调（P0） | payment、order | payment、order、order_status_log | 单元 + 集成（含重复回调） |
| F06 | 订单发货 | 待发货订单可发货，状态变为待签收 | 订单发货（P0） | order、logistics、inventory | order、order_status_log、logistics 物流表、inventory、inventory_log | 单元 + 集成 |
| F07 | 确认收货 | 待签收订单确认后变为已完成 | 确认收货（P1） | order | order、order_status_log | 单元 + 集成 |
| F08 | 超时取消 | 待支付订单超时后自动取消，库存回补 | 超时自动取消（P1） | order、inventory | order、order_status_log、inventory、inventory_log | 集成（含任务触发） |
| F09 | 售后退款 | 仅退款/退货退款流程完整，库存正确回补 | 售后全流程（5.5）：申请/审核（同意、拒绝）/退货物流/确认收货/退款/库存回补/查询 | after-sale、payment、order、inventory | after_sale、after_sale_log、payment_refunds、payment、order、order_status_log、inventory、inventory_log | 单元 + 集成 |
| F10 | 订单查询 | 订单列表和详情查询正确，支持分页和状态筛选 | 订单列表、订单详情（P0） | order | order、order_item、order_status_log | 单元 + 集成 |

> **F09 验收状态（C-7 售后实现落地）**：已完成。全量测试 271 绿（after-sale 38、payment 49（含 14 退款）、inventory 33（含 8 回补）、order 90（含 20 售后事件））；真实服务 e2e 38 断言全过。

**验收条件（F01–F10 全部通过）**：

1. 全部功能可通过 REST API（curl/Postman）调用，Swagger 可访问。
2. 核心业务均有单元测试；F01–F10 均有集成测试；F03 有并发测试。
3. 任一失败场景（F02 库存不足、F04 取消、F08 超时）后库存字段精确回补/不变，inventory_log 流水完整可审计。
4. F05 重复回调不产生重复更新；F09 重复退款、重复库存回补、重复审核均只执行一次（三重幂等）。
5. 本地 docker compose 一键启动，数据库自动初始化（建表 + 测试数据）。

---

## 四、业务状态机

### 4.1 订单状态机（需求文档 5.3.2）

| 状态 | 编码 | 说明 |
|---|---|---|
| 待支付 | PENDING_PAYMENT | 订单创建后初始状态 |
| 待发货 | PENDING_SHIPMENT | 支付成功，等待商家发货 |
| 待签收 | SHIPPED | 商家已发货，等待买家签收 |
| 已完成 | COMPLETED | 买家确认收货或系统自动确认 |
| 已取消 | CANCELLED | 买家主动取消或超时未支付 |
| 退款中 | REFUNDING | 售后申请已通过，等待退款完成 |
| 已关闭 | CLOSED | 退款完成或订单终止 |

```
                     ┌──────────────┐
                     │ PENDING_PAYMENT │ 初始态
                     └──────┬───────┘
        支付成功 ↓          │          ↓ 超时30分钟 / 买家取消
                  ┌────────┴────────┐   ┌────────────┐
                  │ PENDING_SHIPMENT │   │ CANCELLED  │ 终态
                  └────────┬────────┘   └────────────┘
     商家发货 ↓            │            ↓ 仅退款申请通过
                  ┌────────┴────────┐   ┌────────────┐
                  │     SHIPPED     │   │ REFUNDING  │
                  └────────┬────────┘   └─────┬──────┘
  确认收货/自动确认 ↓       │     ↓ 退货退款申请通过 │ ↓ 退款完成
                  ┌────────┴────────┐   ┌────────────┐
                  │    COMPLETED    │───→ 退货退款    │
                  └────────┬────────┘   └────────────┘
                  ┌────────┴────────┐   ┌────────────┐
                  │      终态       │   │   CLOSED   │ 终态
                  └─────────────────┘   └────────────┘
```

**允许的迁移（状态机校验，禁止直接改状态）**：

| 从 | 到 | 触发 | 触发方 |
|---|---|---|---|
| PENDING_PAYMENT | PENDING_SHIPMENT | 支付回调成功（验签 + 幂等） | 系统/回调 |
| PENDING_PAYMENT | CANCELLED | 买家取消（释放锁定库存） | 买家/商家 |
| PENDING_PAYMENT | CANCELLED | 超时 30 分钟自动取消（释放锁定库存） | 系统任务 |
| PENDING_SHIPMENT | SHIPPED | 商家发货（锁定库存转已售，填物流单号） | 商家 |
| PENDING_SHIPMENT | REFUNDING | 仅退款申请审核通过（全额） | 系统 |
| SHIPPED | COMPLETED | 买家确认收货 | 买家 |
| SHIPPED | COMPLETED | 发货超 7 天自动确认收货 | 系统任务 |
| SHIPPED | REFUNDING | 退货退款商家确认收到退货后 | 系统 |
| COMPLETED | REFUNDING | 退货退款商家确认收到退货后 | 系统 |
| REFUNDING | CLOSED | 退款完成 | 系统/支付 |

**约束**：CANCELLED 与 CLOSED 为终态；每次迁移必须写入 order_status_log（时间、操作人、备注）。

### 4.2 库存状态变化（需求文档 5.2.1，每 SKU 三维：available / locked / sold）

| 操作 | 字段变化 | 前置条件 | 幂等键 | 触发场景 |
|---|---|---|---|---|
| 预占（扣减） | available −q，locked +q | `available >= q`（MySQL 原子 UPDATE） | order_no + sku_id + reserve | 下单 F01/F03 |
| 释放 | locked −q，available +q | 预占存在 | order_no + sku_id + release | 取消 F04 / 超时 F08 / 仅退款完成 F09 |
| 扣减确认 | locked −q，sold +q | 预占存在 | order_no + sku_id + confirm | 发货 F06 |
| 售后退补 | sold −q，available +q | 已确认售出 | after_sale_no + sku_id + refund | 退货退款完成 F09 |
| 盘点 | 按需调整 | — | 管理员操作 | 人工调整 |

**不变量**：任何时刻 `available >= 0`；无超卖。每次变动必须写 inventory_log（SKU、变动前/后、变动量、业务单号、类型、时间），支持审计追溯。

### 4.3 支付状态变化（需求文档 5.4，模拟支付）

| 状态 | 说明 |
|---|---|
| PENDING | 支付单创建，等待支付结果 |
| SUCCESS | 支付成功（可指定结果便于测试） |
| FAILED | 支付失败（可指定结果便于测试） |
| REFUNDED | 已退款（售后退款完成后） |

流程：发起支付（订单号 + 支付方式，可指定成功/失败）→ 成功则回调订单系统（验签）→ 订单状态迁移 PENDING_PAYMENT → PENDING_SHIPMENT；失败则订单保持待支付，可重试。支持支付状态查询。

售后退款由 SYSTEM 异步执行（内部退款端点），退款记录落 `payment_refunds` 表（after_sale_no 唯一幂等），支付单状态置为 REFUNDED（refunded_amount 累计）。

**幂等设计**：支付单以「订单号 + 支付方式（或支付单号）」唯一；回调以支付单号为幂等键，重复回调不重复更新支付状态与订单状态。

### 4.4 售后状态变化（需求文档 5.5）

| 状态 | 说明 |
|---|---|
| PENDING_REVIEW | 待商家审核 |
| REVIEW_PASSED | 审核通过（仅退款：进入退款流程；退货退款：待买家填写退货物流） |
| REVIEW_REJECTED | 审核拒绝（终态） |
| RETURN_SHIPPED | 买家已填写退货物流单号（仅退货退款） |
| REFUNDING | 退款执行中（SYSTEM 异步执行；退货退款需商家确认收到退货后触发） |
| COMPLETED | 退款完成，售后关闭（终态） |

```
申请售后 ──→ PENDING_REVIEW ──→ REVIEW_REJECTED（终态）
                    │
                    └──→ REVIEW_PASSED
                              │
             仅退款：─────────┤──→ REFUNDING ──→ COMPLETED（终态）
             退货退款：────────┴──→ RETURN_SHIPPED ──→（商家确认收货）──→ REFUNDING ──→ COMPLETED（终态）
```

**售后类型**（需求文档 5.5.1）：

| 类型 | 适用订单状态 | 退款金额 | 库存回补 |
|---|---|---|---|
| 仅退款 REFUND_ONLY | 待发货 PENDING_SHIPMENT | 全额 | 释放锁定库存（locked −q → available +q） |
| 退货退款 RETURN_REFUND | 待签收 SHIPPED / 已完成 COMPLETED | 按退货明细 | 已售回补（sold −q → available +q） |

**约束**：退款执行幂等（`payment_refunds.after_sale_no` 唯一）；库存回补幂等（inventory_log.biz_key = after_sale_no+sku_id+refund 唯一，仅退款复用 order_no+sku_id+release 取消链路）；重复审核受状态机守卫 + `uk_aftersale_active(order_no,type,status)` 唯一约束 + 应用层检查三重防护；退款完成发 Outbox 双事件：`refund.completed`（order-service 消费，订单 REFUNDING → CLOSED）、`after_sale.inventory_refund`（inventory-service 消费，库存回补）；订单状态迁移写 order_status_log。

---

## 五、幂等接口清单（需求文档 7.2）

| 接口 | 幂等键 | 保障手段 |
|---|---|---|
| 支付回调通知 | 支付单号 | 支付记录状态校验（SUCCESS 已处理则直接返回成功）+ 唯一约束 |
| 订单取消 | 订单号 + 状态 | 状态机守卫：仅 PENDING_PAYMENT 可取消，重复取消幂等返回 |
| 超时自动取消 | 订单号 + 状态 | 状态机守卫 + 任务执行幂等（唯一键/状态判断） |
| 库存预占 / 释放 / 确认 | order_no + sku_id + 操作类型（inventory_log.biz_key） | 唯一约束 + 日志预查 + 状态判断 |
| 售后退款 | 售后单号 | payment_refunds.after_sale_no 唯一约束 + 售后单状态校验（仅 REFUNDING → COMPLETED 执行一次） |
| 售后库存回补 | after_sale_no + sku_id + refund | inventory_log.biz_key 唯一约束 + 日志预查（仅退款复用 order_no + sku_id + release 取消链路） |
| 售后审核（重复审核） | 状态机 + 唯一约束 | 状态机守卫（终态拒绝迁移）+ uk_aftersale_active(order_no, type, status) 唯一 + 应用层检查 |
| 创建订单（网络重试场景） | 请求幂等键（客户端生成） | 简化假设：order 表唯一键（详见第十一章假设 #1） |
| 确认收货 / 自动确认收货 | 订单号 + 状态 | 状态机守卫 |

---

## 六、事务与一致性保证清单

| 业务操作 | 一致性要求 | 实现方案（服务间仅 REST + RabbitMQ Event） |
|---|---|---|
| 订单创建 + 库存预占 | 必须一致，失败回滚（F01/F02/F03） | 订单服务本地事务落库 + **Outbox 本地消息表**，RabbitMQ 事件驱动库存预占；库存预占失败发补偿事件取消订单（最终一致） |
| 支付回调 + 订单状态更新 | 幂等，不重复更新（F05） | 支付服务验签 + 幂等键；订单服务状态机守卫 |
| 订单取消/超时 + 库存释放 | 库存正确回补（F04/F08） | 状态机守卫 + 幂等释放（Outbox 事件） |
| 发货 + 库存确认扣减 | 锁定转已售（F06） | 订单/物流事件驱动库存确认（Outbox 事件） |
| 售后退款 + 库存回补 | 幂等、正确回补（F09） | 退款以 payment_refunds.after_sale_no 幂等；退款完成发 Outbox 双事件：refund.completed（订单 REFUNDING → CLOSED）、after_sale.inventory_refund（库存回补，biz_key 唯一幂等） |

> 设计决策：**不使用分布式事务框架**（总规则禁止），采用「本地事务 + Outbox + RabbitMQ 事件 + 幂等补偿」的最终一致性方案。库存扣减一律走 MySQL 原子 UPDATE（`available >= qty` 条件），保证并发安全。

---

## 七、并发下单验收方案（F03）

**方案**：

1. 库存扣减使用单条原子 SQL（Pessimistic/条件更新，无锁阻塞式）：
   `UPDATE inventory SET available = available - :q, locked = locked + :q WHERE sku_id = :sku AND available >= :q`
   受影响行数 = 0 即库存不足，下单失败。
2. 每个成功预占写入唯一 inventory_log（幂等键唯一约束）。

**测试设计**：

| 层 | 内容 |
|---|---|
| 单元测试 | 原子 SQL 条件更新语义、日志唯一约束 |
| 并发集成测试 | 同一 SKU 初始 available = N，M（如 100）个并发请求各买 1 → 成功数恰为 N，失败数 = M − N；最终 available = 0，locked = N（若订单未支付）；inventory_log 行数 = N；无超卖 |
| 全链路并发测试 | 并发创建订单 + 支付 + 取消混合场景，库存守恒（available + locked + sold 前后一致） |

---

## 八、API 映射（RESTful，服务间调用）

| 服务 | API | 说明 | 对应功能/验收 |
|---|---|---|---|
| gateway | 统一入口 | 路由转发、Token 鉴权、限流（如需） | 安全 7.3 |
| product-service | `POST /api/v1/products` | 创建 SPU + 多 SKU | 5.1 商品创建 |
| product-service | `PATCH /api/v1/products/{id}/status` | 上架/下架 | 5.1 上下架 |
| product-service | `GET /api/v1/products` | 分类/关键词/状态分页查询 | 5.1 商品查询 |
| product-service | `GET /api/v1/products/{id}` | 商品详情（含 SKU） | 5.1 商品详情 |
| inventory-service | `GET /api/v1/inventory/{sku_id}` | 库存查询 | 5.2 库存查询 |
| inventory-service | `POST /internal/inventory/{sku_id}/occupy` | 预占（SYSTEM/service_token，order→inventory） | 5.2 扣减 / F01-F03 |
| inventory-service | `POST /internal/inventory/{sku_id}/release` | 释放（SYSTEM/service_token） | 5.2 释放 / F04/F08/F09 |
| inventory-service | `POST /internal/inventory/{sku_id}/confirm` | 确认扣减（SYSTEM/service_token） | 5.2 确认 / F06 |
| inventory-service | `POST /api/v1/inventory/{sku_id}/adjust` | 盘点（管理员） | 5.2 盘点 |
| order-service | `POST /api/v1/orders` | 创建订单（BUYER） | F01/F02/F03 |
| order-service | `GET /api/v1/orders` | 订单列表（BUYER 视角，分页/状态/时间） | F10 |
| order-service | `GET /api/v1/merchant/orders` | 订单列表（MERCHANT 视角，分页/状态/时间） | F10 |
| order-service | `GET /api/v1/orders/{order_no}` | 订单详情（含明细、状态流转） | F10 |
| order-service | `POST /api/v1/orders/{order_no}/cancel` | 取消订单（BUYER） | F04 |
| order-service | `POST /api/v1/orders/{order_no}/ship` | 发货（MERCHANT，内部调 logistics 建物流单） | F06 |
| order-service | `POST /api/v1/orders/{order_no}/confirm` | 确认收货（BUYER） | F07 |
| order-service | `GET /api/v1/orders/{order_no}/status-log` | 状态流转记录 | 5.3.3 P1 |
| order-service | `POST /api/v1/internal/orders/cancel-expired` | 超时取消（SYSTEM，定时任务/手动触发） | F08 |
| order-service | `POST /api/v1/internal/orders/auto-confirm` | 自动确认收货（SYSTEM，定时任务/手动触发） | P2 |
| payment-service | order-service `GET /internal/orders/{order_no}` | 创建支付/回调时验证订单（SYSTEM，`order:view`） | F05 |
| payment-service | order-service RabbitMQ `payment.succeeded` | PaymentSucceeded 事件，订单推进 PENDING_SHIPMENT | F05 |
| payment-service | `POST /api/v1/payments` | 发起支付（订单号+支付方式，可指定结果，BUYER） | 5.4 / F05 |
| payment-service | `POST /api/v1/payments/callback` | 支付回调（验签 + 幂等，SYSTEM） | 5.4 / F05 |
| payment-service | `GET /api/v1/payments/{order_no}` | 支付状态查询（BUYER/MERCHANT 按隔离） | 5.4 |
| logistics-service | `POST /api/v1/internal/shipments` | 创建物流单（发货，SYSTEM，`logistics:create`） | 5.3.3 发货 / F06 |
| logistics-service | `GET /api/v1/internal/shipments/{order_no}` | 物流信息查询（SYSTEM 内部，未发货 data=null） | 5.3.3 发货 |
| logistics-service | `GET /api/v1/logistics/shipments/{order_no}` | 物流信息查询（BUYER，`logistics:view_self`，只能查自己的订单） | 5.3.3 发货 |
| logistics-service | `POST /api/v1/logistics/shipments/{order_no}/sync` | 物流状态同步（SYSTEM，`logistics:sync`，SHIPPED→IN_TRANSIT→DELIVERED） | 5.5 物流 / F06 |
| order-service | logistics-service `POST /api/v1/internal/shipments` | 发货时创建物流单（SYSTEM，`logistics:create`） | F06 |
| order-service | logistics-service RabbitMQ `order.shipped` | OrderShipped 事件（Outbox→MQ），库存确认扣减 | F06 |
| after-sale-service | `POST /api/v1/after-sales` | 申请售后（类型/原因/凭证可选，BUYER，`after_sale:create`） | 5.5 申请 |
| after-sale-service | `POST /api/v1/after-sales/{id}/review` | 售后审核（同意/拒绝，MERCHANT，`after_sale:audit`） | 5.5 审核 |
| after-sale-service | `POST /api/v1/after-sales/{id}/return-ship` | 填写退货物流单号（BUYER，`after_sale:return_ship`） | 5.5 退货物流 |
| after-sale-service | `POST /api/v1/after-sales/{id}/receive` | 确认收到退货并触发退款（MERCHANT，`after_sale:receive`） | 5.5 确认收货 |
| after-sale-service | `GET /api/v1/after-sales` / `GET /api/v1/after-sales/{id}` | 售后列表/详情（view_self｜audit｜receive 任一，按角色隔离） | 5.5 售后查询 |
| order-service | `POST /api/v1/internal/orders/{order_no}/refunding` | 售后推进退款时订单迁移 REFUNDING（SYSTEM，`order:refund`，已 REFUNDING 幂等返回） | F09 |
| payment-service | `POST /api/v1/internal/payments/refund` | 异步执行退款（SYSTEM，`payment:refund`，payment_refunds.after_sale_no 幂等） | F09 |
| after-sale-service | `POST /api/v1/internal/after-sales/refund-retry` | 退款重试（SYSTEM，`payment:refund`，手动触发立即重试） | F09 |
| after-sale-service | order-service RabbitMQ `refund.completed` | RefundCompleted 事件（Outbox→MQ），订单 REFUNDING → CLOSED | F09 |
| after-sale-service | inventory-service RabbitMQ `after_sale.inventory_refund` | （RefundCompleted 同事务），库存回补（幂等） | F09 |

> 所有对外 API 需要 Token 鉴权（gateway 层校验）；支付回调需签名验证；手机号等敏感字段脱敏展示。
> 角色 / 权限 / 数据隔离详见 角色模型-role-model.md、权限模型-permission-model.md、数据隔离-data-isolation.md、角色API矩阵-role-api-matrix.md（角色与权限设计阶段产出）。

---

## 九、数据表映射（需求文档第六章，字段可按需扩展）

| 服务（库） | 数据表 | 关键字段（核心） | 对应验收 |
|---|---|---|---|
| gateway | `user`、`role`、`permission`、`user_role`、`role_permission` | RBAC 权限五表（user.merchant_id 区分买家/商家账号） | 7.3 安全，详见 权限模型-permission-model.md |
| product-service | `category` | id、name、parent_id | 5.1 |
| product-service | `spu` | id、name、category_id、status（上/下架） | 5.1 / F01 |
| product-service | `sku` | id、spu_id、销售属性、price | 5.1 / F01 |
| inventory-service | `inventory` | sku_id（唯一）、available、locked、sold、version | 5.2 / F01-F04/F06/F08/F09 |
| inventory-service | `inventory_log` | id、sku_id、变动前后、变动量、类型、业务单号、唯一幂等键、时间 | 5.2.3 审计 |
| order-service | `order` | order_no（唯一）、user_id、金额、收货信息、状态、超时时间 | F01-F10 |
| order-service | `order_item` | id、order_id、sku_id、数量、单价、小计 | F01/F10 |
| order-service | `order_status_log` | id、order_id、从状态、到状态、操作人、备注、时间 | P1 / F10 |
| payment-service | `payment` | id、order_no、支付单号（唯一）、方式、金额、状态、回调幂等键、回调时间 | 5.4 / F05 |
| payment-service | `payment_refunds` | id、payment_no、order_no、after_sale_no（唯一幂等）、amount、status、refunded_at | 5.5 / F09 |
| logistics-service | `logistics_shipment` | id、order_no、物流单号、物流公司、发货时间、状态 | 5.3.3 / F06 |
| after-sale-service | `after_sale` | id、order_no、order_item 维度、类型、原因、金额、状态、唯一键 uk_aftersale_active(order_no,type,status) | 5.5 / F09 |
| after-sale-service | `after_sale_log` | id、after_sale_id、状态流转、操作人、时间 | 5.5 / F09 |

> `logistics_shipment` 表为需求文档第六章未列出、但订单功能清单（5.3.3"商家填写物流单号"）明确要求的扩展表（需求文档允许"字段不限于此，可根据需要扩展"）。
> 各服务数据库相互独立，禁止跨库访问；服务间仅 REST + RabbitMQ Event。

---

## 十、测试映射

| 层 | 内容 | 对应 |
|---|---|---|
| 单元测试（每服务） | 状态机迁移合法性、金额计算、库存不变式、幂等键冲突处理、脱敏、签名校验 | F01–F10 核心逻辑 |
| 集成测试 | F01–F10 全链路（真实 MySQL，测试库），含重复回调、重复取消、重复退款场景 | F01–F10 |
| 并发测试 | F03 防超卖（原子 SQL 语义 + 多线程并发），库存守恒 | F03 |
| 定时任务测试 | 超时取消（30 分钟）触发正确、幂等；自动确认收货（7 天） | F08 / P2 |
| 接口测试 | 分页、状态筛选、错误码、Token 鉴权、手机号脱敏 | F10 / 7.3 |

---

## 十一、必须交付物 vs 加分项（需求文档第九章）

### 11.1 必须交付

| 交付物 | 说明 |
|---|---|
| 源代码仓库 | 完整可运行代码，Git 提交记录清晰 |
| 设计说明文档 | 系统架构图、数据库 ER 图、核心流程说明（订单创建/库存扣减/状态流转）、技术选型说明、本地启动指南 |
| API 文档 | 所有接口请求/响应说明（OpenAPI/Swagger） |
| 数据库初始化脚本 | 建表语句 + 测试数据 |
| 单元测试 + 集成测试 | 核心业务覆盖 |

### 11.2 加分项（视进度）

Docker 一键部署脚本（按总规则列为必须）、压测报告、线上 Demo、数据统计接口（5.6）。

---

## 十二、简化假设（需求文档第十三章要求记录）

1. **创建订单幂等**：客户端生成请求幂等键（`client_request_id`），订单表唯一约束兜底，用于网络重试场景；需求文档未明确要求，作为增强设计。
2. **运费简化**：订单金额 = 明细金额之和 + 运费 − 0（优惠暂不实现，需求文档 5.3.1 明确简化）；运费由创建订单请求传入，不实现复杂运费规则。
3. **支付为模拟实现**：无真实网关；支付接口可指定成功/失败结果；回调签名采用简单 HMAC/Token 方案（需求文档仅要求"验证回调签名"）。
4. **认证简化**：简单 Token 机制（gateway 统一校验），不做 OAuth/用户中心。
5. **部分退货**：需求文档未明确订单多 SKU 时是否支持部分退货，假设按 order_item 维度申请退货退款，退款金额按明细计算。
6. **库存回补时机**：售后回补发生在**退款完成**时（而非申请通过时），与支付退款一致；仅退款释放锁定库存、退货退款回补已售库存。
7. **定时任务**：超时取消 30 分钟从订单创建时刻起算（`orders.expire_at`）；自动确认收货 7 天从发货时刻起算（`orders.shipped_at`）；由 order-service 调度线程（`OrderJobScheduler`，`Event.wait` 可中断，默认 60s 间隔）批量扫描 + `FOR UPDATE SKIP LOCKED` 并发安全执行，同时提供 `POST /api/v1/internal/orders/cancel-expired`、`/auto-confirm` 手动触发入口（SYSTEM 专属）；所有状态变更经状态机，取消后库存释放幂等（inventory `release` 幂等键），释放失败由补偿扫描最终一致回补（`orders.stock_released` 标记）。
8. **支付失败可重试**：支付失败订单保持待支付，可再次发起支付。
9. **分库分表不实现**：单表百万级规模下通过索引设计满足查询需求；演进方案在架构文档中说明（需求文档 12.3 为面试考察点，非实现要求）。
10. **部署形态**：单机 Docker Compose 部署全部服务，本地一键启动。
11. **管理员 = 商家高权限操作**：需求文档 5.2「库存盘点：管理员手动调整」未定义独立管理员角色，解读为 MERCHANT 角色执行库存调整（`inventory:adjust`），见 [角色模型-role-model.md](角色模型-role-model.md) 假设 #A1。
12. **订单单一商家归属**：需求文档未定义店铺/跨店维度，订单仅归属一个商家（`order.merchant_id`），是 MERCHANT 数据隔离的前提，见 [数据隔离-data-isolation.md](数据隔离-data-isolation.md) 假设 #A2。

---

## 十三、需求歧义记录（需求文档第十三章要求记录）

| # | 歧义点 | 需求文档依据 | 采用的解读 |
|---|---|---|---|
| 1 | 已完成（COMPLETED）订单的退货退款时间窗口 | 5.5.1 仅写"待签收/已完成状态下可申请退货退款" | 无额外时间窗口限制，确认收货后仍可申请 |
| 2 | 退款时库存回补的具体时机 | 5.5.1、7.2 仅要求"流程完整、正确回补、一致性" | 退款完成时回补（假设 #6） |
| 3 | 仅退款是否必须全额 | 5.5.1"买家可申请全额退款" | 仅退款固定全额；退货退款按明细金额 |
| 4 | 超时取消的起算时间 | 5.3.3"超过 30 分钟未支付" | 从订单创建起算（假设 #7） |
| 5 | 订单金额中运费来源 | 5.3.1"金额 = 明细之和 + 运费 − 优惠" | 运费请求传入，默认 0（假设 #2） |
| 6 | 物流单号存储归属 | 6.x 未列物流表，5.3.3 要求填物流单号 | 物流服务独立 `logistics_shipment` 表（第九章说明） |
| 7 | 自动确认收货后订单是否仍可售后退款 | 5.5.1 退货退款适用"已完成" | 可以（歧义 #1） |
| 8 | 支付回调与发起支付接口的耦合 | 5.4"支付成功后通过回调接口通知" | 模拟支付接口内直接触发回调（同一测试进程），回调接口独立提供，支持手工调用 |
| 9 | 跨店订单归属 | 订单模型（5.3.1）未定义店铺/商户维度 | 订单单一商家归属（假设 #12），跨店拆单作为演进方案在架构文档说明 |

---

## 十四、后续阶段路线（与内部文件阶段计划对齐）

| 阶段 | 内容 |
|---|---|
| 阶段2 | 微服务架构设计（服务职责/边界/调用关系/REST/RabbitMQ 事件关系） |
| 阶段3 | 项目骨架（services/ 7 个服务 + shared/ + tests/） |
| 阶段4 | MySQL 数据库与 Alembic（建表 + 初始化脚本） |
| 阶段5 | 公共基础设施（配置/日志/鉴权/异常/幂等框架/Outbox 基础） |
| 阶段6 | 商品服务 |
| 阶段7 | 库存服务与防超卖 |
| 阶段8 | 订单服务 |
| 阶段9 | 支付服务 |
| 阶段10 | 物流服务 |
| 阶段11 | 订单超时任务 |
| 阶段12 | 售后服务 |
| 阶段13 | Outbox 与 RabbitMQ 最终一致性 |
| 阶段14 | F01–F10 最终验收 |
| 阶段15 | 性能与并发测试 |
| 阶段16 | Docker 一键部署 |
| 阶段17 | 最终交付文档（架构图/ER 图/API 文档/启动指南） |
| 阶段18 | 最终代码审计与交付检查 |

---

*本矩阵为阶段1唯一产出物；后续阶段（2–18）将基于本矩阵逐阶段实施。*

# 库存流程设计（Inventory Flow）

> 依据：需求矩阵-requirements-matrix.md 4.2 库存状态变化 + 5.2 库存管理 + F01/F02/F03/F04/F08/F09
> 核心红线：**MySQL 为库存最终数据源**；原子 UPDATE 防超卖；所有变动写 inventory_log
> 配套：架构-architecture.md / 订单流程-order-flow.md / 一致性-consistency.md
> 阶段18 审计：本流程设计已全部实现，并已与实际代码核对一致（原子 UPDATE 扣减防超卖/OCCUPY·RELEASE·CONFIRM·REFUND 流水/预留表幂等均相符）。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、库存模型

每个 SKU 维护三个字段（inventory 表，sku_id 唯一）：

| 字段 | 含义 | 初始 | 说明 |
|---|---|---|---|
| `available` | 可售库存 | 上架初始化 | 当前可售卖数量 |
| `locked` | 锁定库存 | 0 | 已下单未发货的占用 |
| `sold` | 已售库存 | 0 | 累计已售出 |

**不变量**：

- `available >= 0`（任何时刻，防超卖的根本约束）
- 库存守恒：操作前后 available + locked + sold 总量不变（发货确认、退款回补均只是分量转移）

---

## 二、库存操作流（状态机）

```mermaid
stateDiagram-v2
    [*] --> AVAILABLE : 上架/盘点入库存

    state "可售 available" as AVAILABLE
    state "锁定 locked" as LOCKED
    state "已售 sold" as SOLD

    AVAILABLE --> LOCKED : occupy 预占（下单，原子条件 available>=qty）
    LOCKED --> AVAILABLE : release 释放（取消/超时/仅退款完成）
    LOCKED --> SOLD : confirm 扣减确认（发货）
    SOLD --> AVAILABLE : refund 回补（退货退款完成）
    AVAILABLE --> AVAILABLE : adjust 盘点（正负调整，仅 MERCHANT）
```

> 注：release 的三种触发（取消 F04、超时 F08、仅退款完成 F09）幂等键一致（order_no+sku_id+release），由调用方保证业务侧只触发一次；重复触发由状态机/唯一约束拦截。退货退款回补（F09）为 refund 操作，幂等键 after_sale_no+sku_id+refund（见下表）。

---

## 三、五种操作的原子语义

| 操作 | 端点（内部） | SQL 语义 | 前置条件 | 幂等键（inventory_log.biz_key 唯一） |
|---|---|---|---|---|
| 预占 occupy | `POST /internal/inventory/{sku_id}/occupy` | `UPDATE inventory SET available=available-:q, locked=locked+:q WHERE sku_id=:id AND available>=:q` | 行存在、受影响行数=1 | `order_no + sku_id + occupy` |
| 释放 release | `POST /internal/inventory/{sku_id}/release` | `UPDATE inventory SET locked=locked-:q, available=available+:q WHERE sku_id=:id AND locked>=:q` | 锁定充足 | `order_no + sku_id + release` |
| 确认 confirm | `POST /internal/inventory/{sku_id}/confirm` | `UPDATE inventory SET locked=locked-:q, sold=sold+:q WHERE sku_id=:id AND locked>=:q` | 锁定充足 | `order_no + sku_id + confirm` |
| 回补 refund | `POST /internal/inventory/{sku_id}/refund` | `UPDATE inventory SET sold=sold-:q, available=available+:q WHERE sku_id=:id AND sold>=:q` | 已售充足 | `after_sale_no + sku_id + refund` |
| 盘点 adjust | `POST /api/v1/inventory/{sku_id}/adjust`（MERCHANT） | `UPDATE inventory SET available=available+:delta WHERE sku_id=:id AND available+:delta>=0` | 调整后不得为负 | `adjust + 操作人 + 时间戳` |

**并发安全（F03）**：所有变动是**单条条件 UPDATE 原子语句**，无读-改-写窗口；`available>=:q` 条件使并发抢占时只有一个事务成功（受影响行数=0 即库存不足），**不存在超卖**。

**幂等机制**：

1. 每次成功变动必须插入 `inventory_log`（biz_key 唯一约束）——同一幂等键重复调用：先查日志，命中则直接返回原结果（幂等）；
2. 业务调用方（order/after-sale）携带幂等键重试；补偿（下单落库失败 release）复用同一幂等键，不会重复释放；
3. 日志唯一约束与 UPDATE 在同一事务内（inventory-service 本地事务）：**要么扣减+日志都成功，要么都不发生**。

---

## 四、inventory_log 流水设计

| 字段 | 说明 |
|---|---|
| id | 自增主键 |
| sku_id | 目标 SKU |
| biz_key（唯一） | 幂等键（order_no+sku_id+op / after_sale_no+sku_id+refund / ...） |
| op_type | occupy / release / confirm / refund / adjust |
| quantity | 变动数量（adjust 可为负） |
| before_available / after_available | 变动前后可售（审计用） |
| before_locked / after_locked | 变动前后锁定 |
| before_sold / after_sold | 变动前后已售 |
| biz_no | 业务单号（order_no / after_sale_no） |
| operator | 操作人（SYSTEM / MERCHANT 账号） |
| remark | 备注 |
| created_at | 时间（索引） |

**用途**：审计追溯（需求 5.2.3）、幂等判重、对账（可核对业务单的完整库存轨迹）。

---

## 五、Redis 缓存策略（非一致性依据）

| 项目 | 设计 |
|---|---|
| Key | `inv:{sku_id}` → JSON {available, locked, sold, updated_at} |
| 读路径 | 库存查询优先读缓存；未命中回源 MySQL 并回填 |
| 失效 | 任何写操作（occupy/release/confirm/refund/adjust）事务提交后 **DEL 对应 key**（读写简单一致，避免计数缓存不一致） |
| 兜底 | Redis 故障 → 直接回源 MySQL，正确性不受影响 |
| 红线 | **禁止**用 Redis 计数做主扣减决策；Redis 只读缓存，MySQL 始终是最终一致性的唯一依据 |

**可选优化（不实现）**：热点 SKU 用 Redis 预扣减 + 异步批量回写 MySQL，需配合对账与补偿——本阶段不采用（需求矩阵约定 MySQL 原子更新为主方案）。

---

## 六、库存与业务链路联动

### 6.1 下单预占（F01/F02/F03）— 同步

```
order-service → inventory-service occupy（同步 REST + 幂等键）
```
失败（库存不足）→ 订单不创建，返回 409（F02）；成功 → 订单落库；落库失败 → 补偿 release（幂等）。

### 6.2 取消/超时释放（F04/F08）— 同步

```
order-service → inventory-service release（同步 REST + 幂等键）
```
状态机守卫保证每笔订单只触发一次有效释放。

### 6.3 发货确认（F06）— 异步事件

```
order-service 发货事务（含 outbox）→ RabbitMQ order.inventory_confirmed
→ inventory-service 消费（manual ack + 幂等）→ confirm：locked→sold
```

### 6.4 售后回补（F09）— 异步事件

```
after-sale-service 退款完成（含 outbox，双事件）→ RabbitMQ after_sale.inventory_refund
→ inventory-service 消费（manual ack + 幂等）
   REFUND_ONLY：release（op_type=release，locked→available，幂等键 order_no+sku_id+release）
   RETURN_REFUND：refund（op_type=refund，sold→available，幂等键 after_sale_no+sku_id+refund）
（另一事件 refund.completed 由 order-service 消费：订单 REFUNDING→CLOSED）
```

---

## 七、库存对账（兜底，可选加分）

| 对账项 | 规则 | 处置 |
|---|---|---|
| 预占滞留 | locked 中 order_no 对应的订单不存在/已取消但未释放 | 告警 + 自动补 release |
| 锁定不足 | release/confirm 时 locked<q（应不可能，原子条件保证） | 告警 |
| 流水完整性 | 业务单（订单/售后）存在但 inventory_log 缺失 | 告警 |
| 守恒校验 | 同一 SKU 总变动代数和不等于最终三字段 | 告警 |

---

## 八、F03 并发验收测试设计

| 层 | 用例 |
|---|---|
| 单元（SQL 语义） | 原子 UPDATE 条件：available=5 时，6 并发各扣 1 → 恰 5 行成功；inventory_log 恰 5 条 |
| 集成（服务层） | 初始 available=50，100 个并发下单请求各买 1 → 成功 50、失败 50（明确错误）；终态 available=0、locked=50（未支付）；无超卖 |
| 全链路 | 并发下单+支付+取消混合 → 库存守恒（available+locked+sold 总量不变） |
| 幂等 | 同一幂等键重复 occupy/release/confirm → 只执行一次，日志唯一 |

---

## 九、库存相关时序图（总览）

```mermaid
flowchart LR
    A["下单 F01<br/>occupy 同步<br/>available>=qty"] --> B["预占完成<br/>available↓ locked↑"]
    B -->|"取消/超时 F04/F08<br/>release 同步"| C["释放<br/>locked↓ available↑"]
    B -->|"发货 F06<br/>confirm 异步事件"| D["确认<br/>locked↓ sold↑"]
    D -->|"退货退款完成 F09<br/>refund 异步事件"| E["回补<br/>sold↓ available↑"]
    B -->|"仅退款完成 F09<br/>release 异步事件"| C
```

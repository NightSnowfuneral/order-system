# 订单流程设计（Order Flow）

> 依据：需求矩阵-requirements-matrix.md 4.1 订单状态机 + 5.3 功能清单 + F01/F04/F05/F06/F07/F08/F09
> 配套：架构-architecture.md / 库存流程-inventory-flow.md / 一致性-consistency.md / 角色API矩阵-role-api-matrix.md
> 阶段18 审计：本流程设计已全部实现，并已与实际代码核对一致（7 状态状态机/库存预占/事件推进/超时任务均相符；取消路径含 stock_released 标记的幂等补偿，见 一致性-consistency.md）。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、订单状态机

| 状态 | 编码 | 说明 |
|---|---|---|
| 待支付 | PENDING_PAYMENT | 创建后初始状态 |
| 待发货 | PENDING_SHIPMENT | 支付成功 |
| 待签收 | SHIPPED | 商家发货 |
| 已完成 | COMPLETED | 确认收货/自动确认 |
| 已取消 | CANCELLED | 主动取消/超时未支付 |
| 退款中 | REFUNDING | 售后执行退款（SYSTEM 内部端点 /refunding 进入） |
| 已关闭 | CLOSED | 退款完成（消费 refund.completed 事件进入；终态） |

```mermaid
stateDiagram-v2
    [*] --> PENDING_PAYMENT : 创建订单
    PENDING_PAYMENT --> PENDING_SHIPMENT : 支付回调成功(幂等)
    PENDING_PAYMENT --> CANCELLED : 买家取消 / 超时30分钟
    PENDING_SHIPMENT --> SHIPPED : 商家发货
    PENDING_SHIPMENT --> REFUNDING : 仅退款执行退款（内部 /refunding）
    SHIPPED --> COMPLETED : 买家确认收货 / 7天自动确认
    SHIPPED --> REFUNDING : 退货退款收货后执行退款（内部 /refunding）
    COMPLETED --> REFUNDING : 退货退款收货后执行退款（内部 /refunding）
    REFUNDING --> CLOSED : 消费 refund.completed(幂等)
    CANCELLED --> [*]
    CLOSED --> [*]
```

**守卫规则（Domain 层强制）**：

1. 每个迁移必须符合上表，非法迁移抛领域异常；
2. 每次迁移写入 order_status_log（order_id、from、to、operator、remark、time）；
3. **禁止绕过状态机直接 UPDATE order.status**；重复迁移（重复回调/重复取消）被守卫拦截后返回幂等成功（原状态返回）；
4. CANCELLED / CLOSED 为终态，不可再迁移；
5. 库存联动：PENDING_PAYMENT→CANCELLED 释放锁定；PENDING_SHIPMENT→SHIPPED 触发确认；REFUNDING→CLOSED 由消费 refund.completed 事件驱动；库存回补由消费 after_sale.inventory_refund 事件驱动。

**状态-库存-支付联动总表**：

| 迁移 | 库存动作 | 触发方 | 方式 |
|---|---|---|---|
| →PENDING_PAYMENT | occupy（下单时同步完成） | order | 同步 REST |
| →PENDING_SHIPMENT | 无 | payment 回调 | 同步 REST + outbox 兜底 |
| →CANCELLED | release 锁定 | order（用户/定时） | 同步 REST |
| →SHIPPED | confirm 锁定→已售 | order 发货后 | Outbox 事件异步 |
| →COMPLETED | 无 | order | 本地 |
| →REFUNDING | 无（库存保持） | after-sale 执行退款时同步调用内部端点 /refunding（SYSTEM） | 同步 REST（幂等） |
| →CLOSED | 无（库存回补由 after_sale.inventory_refund 事件独立驱动：仅退 release 锁定 / 退返 refund 已售→可售） | 消费 refund.completed（订单关闭）/ after_sale.inventory_refund（库存回补） | Outbox 事件异步（双事件） |

---

## 二、创建订单（F01 / F02 / F03）

```mermaid
sequenceDiagram
    autonumber
    participant B as BUYER
    participant G as gateway
    participant O as order-service
    participant P as product-service
    participant I as inventory-service

    B->>G: POST /api/v1/orders<br/>{client_request_id, items, address...}
    G->>G: JWT 校验 + order:create 权限
    G->>O: 转发（透传 user_id）
    O->>O: 幂等检查 client_request_id（已处理→返回原结果）
    O->>P: GET /internal/products/{sku_id}/check<br/>校验商品存在且上架、取价格
    alt 商品校验失败
        P-->>O: 错误
        O-->>B: 400 明确错误
    end
    O->>I: POST /internal/inventory/{sku_id}/occupy<br/>{order_no, sku_id, qty, biz_key}
    I->>I: 原子 UPDATE inventory<br/>SET available=available-q, locked=locked+q<br/>WHERE sku_id=? AND available>=q
    alt 受影响行数 = 0（库存不足 F02）
        I-->>O: INSUFFICIENT_INVENTORY
        O-->>B: 409 明确错误，库存不变
    else 成功
        I-->>O: OK（已写 inventory_log）
    end
    O->>O: 本地事务：insert order + order_item<br/>+ order_status_log(PENDING_PAYMENT)<br/>金额=明细之和+运费
    alt 落库失败（补偿）
        O->>I: POST /internal/inventory/{sku_id}/release（幂等补偿）
    end
    O-->>B: 201 订单号 order_no（待支付）
```

**要点**：

- 全链路同步：F02 要求"库存不足时下单失败"必须同步感知结果；
- 并发安全：原子 UPDATE 条件 `available >= qty`，多用户同时下单同一 SKU 只有一个成功（F03）；
- 幂等：`client_request_id` 唯一约束防重试重复下单；occupy 幂等键 `order_no+sku_id` 防补偿混乱；
- 商品校验含状态（仅上架可购买）与价格快照（订单金额以校验时价格为准）。

---

## 三、支付与回调（F05）

```mermaid
sequenceDiagram
    autonumber
    participant B as BUYER
    participant G as gateway
    participant PY as payment-service
    participant O as order-service

    B->>G: POST /api/v1/payments {order_no, method,<br/>指定 success/fail}
    G->>PY: 转发（校验 payment:create + 订单归属）
    PY->>PY: 本地事务 insert payment(PENDING)
    alt 指定失败
        PY->>PY: payment→FAILED
        PY-->>B: 支付失败（订单保持待支付可重试）
    else 指定成功
        PY->>PY: payment→SUCCESS
        PY->>O: POST /internal/orders/notify-payment<br/>{payment_no, order_no}(幂等)
        O->>O: 状态机 PENDING_PAYMENT→PENDING_SHIPMENT<br/>+ status_log
        O-->>PY: OK
        PY-->>B: 支付成功
    end

    rect rgb(240,248,255)
    Note over PY,O: 重复回调 / 手动回调
    B->>G: POST /api/v1/payments/callback {payment_no, sign}
    G->>PY: 转发（验签：HMAC）
    PY->>PY: 幂等检查 payment_no（SUCCESS 已处理→返回原结果）
    PY->>O: notify-payment（幂等）
    O->>O: 状态机守卫：已为 PENDING_SHIPMENT → 幂等成功
    PY-->>B: 回调成功
    end
```

**兜底**：同步 notify 失败 → payment 本地事务已提交，outbox 写入 `payment.payment_notified` 事件 → relay 重试（最终一致）；对账任务兜底。

---

## 四、取消订单（F04）与超时取消（F08）

```mermaid
sequenceDiagram
    autonumber
    participant B as BUYER
    participant G as gateway
    participant O as order-service
    participant I as inventory-service

    B->>G: POST /api/v1/orders/{order_no}/cancel
    G->>O: 转发（校验 order:cancel_self + buyer_id 归属）
    O->>O: 状态机守卫：仅 PENDING_PAYMENT 可取消<br/>（否则幂等返回/403）
    O->>I: POST /internal/inventory/{sku_id}/release<br/>{order_no, sku_id, qty}(幂等键)
    I->>I: 原子 UPDATE<br/>locked=locked-q, available=available+q<br/>+ inventory_log
    O->>O: 本地事务：status→CANCELLED + status_log
    O-->>B: 成功，库存已回补
```

**超时取消（F08，定时任务）**：

```mermaid
sequenceDiagram
    autonumber
    participant S as 调度器 OrderJobScheduler（线程轮询，默认60s）<br/>或手动 POST /api/v1/internal/orders/cancel-expired
    participant O as order-service（SYSTEM 身份）
    participant I as inventory-service

    S->>O: 触发一轮超时取消（SYSTEM service identity，BUYER/MERCHANT 403）
    O->>O: 批量扫描 expire_at 已过且状态=PENDING_PAYMENT<br/>FOR UPDATE SKIP LOCKED（多实例不重复处理）
    loop 每笔过期订单（先迁移后释放，失败不阻塞批次）
        O->>O: 状态机：PENDING_PAYMENT → CANCELLED（cancelled_at + status_log，operator=SYSTEM）<br/>迁移成功先 commit
        O->>I: release（幂等，biz_key=order_no+sku+release）
        O->>O: 释放成功 → stock_released=1（commit）
    end
    Note over O: 补偿扫描：CANCELLED + 超时标记 + stock_released=0 →<br/>幂等补释放（释放失败下轮重试，最终一致）
    O-->>S: 处理报告（processed 数）
```

**要点**：30 分钟从订单创建时刻起算（需求矩阵假设 #7）；任务与用户取消并发时由状态机守卫保证只有一笔生效、库存只释放一次。

---

## 五、发货（F06）

```mermaid
sequenceDiagram
    autonumber
    participant M as MERCHANT
    participant G as gateway
    participant O as order-service
    participant L as logistics-service
    participant I as inventory-service
    participant Q as RabbitMQ

    M->>G: POST /api/v1/orders/{order_no}/ship {company, tracking_no}
    G->>O: 转发（校验 order:ship + merchant_id 归属）
    O->>O: 状态机守卫：仅 PENDING_SHIPMENT 可发货
    O->>L: POST /internal/logistics/shipments<br/>{order_no, company, tracking_no}(幂等键=order_no)
    L->>L: insert logistics_shipment（唯一 order_no）
    L-->>O: OK
    O->>O: 本地事务：status→SHIPPED + status_log<br/>+ outbox(order.inventory_confirmed)
    O-->>M: 发货成功（待签收）
    Note over O,Q,I: 异步确认（最终一致）
    Q->>I: 消费 order.inventory_confirmed（manual ack + 幂等）
    I->>I: confirm：locked-q, sold+q + inventory_log
```

**要点**：物流单以 order_no 唯一（重复发货幂等）；库存确认异步执行（不影响发货主链路）；confirm 幂等键 `order_no+sku_id+confirm`。

---

## 六、确认收货（F07）与自动确认（P2）

```mermaid
sequenceDiagram
    autonumber
    participant B as BUYER
    participant O as order-service

    B->>O: POST /api/v1/orders/{order_no}/confirm
    O->>O: 状态机守卫：仅 SHIPPED 可确认（buyer_id 归属校验）
    O->>O: status→COMPLETED + status_log
    O-->>B: 已完成
    Note over O: 自动确认：调度器线程 / 手动 POST /api/v1/internal/orders/auto-confirm<br/>发货时间 + 7 天且状态=SHIPPED → COMPLETED（SYSTEM 身份）<br/>FOR UPDATE SKIP LOCKED + 状态机守卫幂等
```

---

## 七、售后对订单状态的影响（F09）

| 售后类型 | 适用订单状态 | 退款范围 | 审核通过后 | 订单进入 REFUNDING 的时机 |
|---|---|---|---|---|
| 仅退款 REFUND_ONLY | PENDING_SHIPMENT | 整单全额=订单总额，明细全量快照 | REVIEW_PASSED（落库） | 审核通过后同步执行退款（内部 /refunding） |
| 退货退款 RETURN_REFUND | SHIPPED / COMPLETED | 按 order_item 明细部分退货，退款金额=Σqty×unit_price | REVIEW_PASSED（不退款，等买家发货） | 买家填退货物流 RETURN_SHIPPED → 商家确认收货后同步执行退款 |

**退款执行链路**（仅退款：审核通过后立即执行；退货退款：商家确认收货后执行，链路相同）：

```mermaid
sequenceDiagram
    autonumber
    participant B as BUYER
    participant M as MERCHANT
    participant A as after-sale-service
    participant O as order-service
    participant PY as payment-service
    participant Q as RabbitMQ
    participant I as inventory-service

    B->>A: POST /api/v1/after-sales（类型/原因）
    A->>A: 校验订单归属与适用状态 → insert after_sale(PENDING_REVIEW) + log
    M->>A: 商家审核 POST /after-sales/{id}/review
    alt 驳回（必须填原因）
        A->>A: after_sale→REVIEW_REJECTED（终态，可重新申请）
    else 同意
        A->>A: after_sale→REVIEW_PASSED + log
        Note over A: 仅退款：REVIEW_PASSED 后立即执行退款<br/>退货退款：买家 POST /after-sales/{id}/return-ship → RETURN_SHIPPED<br/>→ 商家 POST /after-sales/{id}/confirm-refund（确认收货）后才执行退款
        A->>O: POST /internal/orders/{order_no}/refunding（SYSTEM，幂等）
        O->>O: 订单→REFUNDING + status_log（operator=SYSTEM）
        A->>PY: POST /internal/payments/refund {after_sale_no, order_no, amount}（幂等）
        PY->>PY: 最新 SUCCESS 支付单→REFUNDED + payment_refunds 记录
        PY-->>A: OK
        A->>A: after_sale→COMPLETED + log<br/>+ outbox(refund.completed + after_sale.inventory_refund)
        Q->>O: 消费 refund.completed → order REFUNDING→CLOSED（状态机，幂等）
        Q->>I: 消费 after_sale.inventory_refund → 回补库存（幂等）
    end
```

**失败重试**（各步幂等，可安全重试）：

| 失败点 | 售后状态 | 重试方式 |
|---|---|---|
| order /refunding 调用失败 | 仅退款停在 REVIEW_PASSED；退货退款停在 RETURN_SHIPPED（不推进） | 调度器（300s 超时）+ 手动端点 _execute_refund 重试 |
| payment refund 调用失败 | after_sale→REFUNDING | 同上 |

**要点**：审核驳回必须填原因（REVIEW_REJECTED 终态，可重新申请）；退款执行幂等（order /refunding、payment refund 均幂等，同状态迁移幂等返回）；订单状态 REFUNDING→CLOSED 由消费 refund.completed 事件驱动（order-service 是订单状态的唯一写入者）；库存回补由 after_sale.inventory_refund 事件独立驱动，按售后类型区分（仅退=释放锁定，退返=已售回可售）；支付与售后的退款幂等细节见 一致性-consistency.md。

---

## 八、订单查询（F10）

| 查询 | 端点 | 数据范围 | 索引 |
|---|---|---|---|
| 买家订单列表 | `GET /api/v1/orders` | `buyer_id` + 状态/时间筛选 + 分页 | (buyer_id, created_at desc)、status |
| 商家订单列表 | `GET /api/v1/merchant/orders` | `merchant_id` + 状态/时间筛选 + 分页 | (merchant_id, created_at desc)、status |
| 订单详情 | `GET /api/v1/orders/{order_no}` | 归属校验 + 明细 + 状态流转 | order_no 唯一索引 |

---

## 九、订单相关完整时序（总览图）

```mermaid
flowchart LR
    A["创建订单 F01<br/>occupy(同步)"] --> B["待支付 PENDING_PAYMENT"]
    B -->|"支付成功 F05<br/>notify(同步+outbox兜底)"| C["待发货 PENDING_SHIPMENT"]
    B -->|"取消/超时 F04/F08<br/>release(同步)"| D["已取消 CANCELLED"]
    C -->|"发货 F06<br/>logistics+confirm(异步)"| E["待签收 SHIPPED"]
    C -->|"仅退款 F09<br/>审核通过"| F["退款中 REFUNDING"]
    E -->|"确认收货 F07/自动确认"| G["已完成 COMPLETED"]
    E -->|"退货退款 F09"| F
    G -->|"退货退款 F09"| F
    F -->|"refund.completed → order CLOSED<br/>after_sale.inventory_refund → inventory 回补"| H["已关闭 CLOSED"]
```

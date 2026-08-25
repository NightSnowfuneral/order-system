# 物流与发货流程（需求 5.5 发货/物流 + 确认收货）

发货 → 物流单（logistics-service 独立库）→ OrderShipped 事件（Outbox → RabbitMQ，
inventory-service 消费确认扣减）→ 物流状态同步（模拟第三方回传）→ 确认收货。
订单状态机：PENDING_SHIPMENT → SHIPPED → COMPLETED（确认收货）。

> 阶段18 审计：已与实际实现核对一致（发货/确认收货/物流单幂等，F06/F07 实测）；物流单创建为内部端点（SYSTEM 角色 + `logistics:create`），网关拦截 internal 前缀不对外。

## 一、角色与权限

| 角色 | 动作 | 端点 | 权限 |
|---|---|---|---|
| MERCHANT | 发货（填物流公司/单号） | `POST /api/v1/orders/{order_no}/ship` | `order:ship` |
| BUYER | 查看物流信息 | `GET /api/v1/logistics/shipments/{order_no}` | `logistics:view_self`（只能查自己的订单，403 越权） |
| BUYER | 确认收货 | `POST /api/v1/orders/{order_no}/confirm` | `order:confirm_self` |
| SYSTEM | 创建物流单（order-service 服务间调用） | `POST /api/v1/internal/shipments` | `logistics:create` |
| SYSTEM | 服务间物流查询（订单详情聚合） | `GET /api/v1/internal/shipments/{order_no}` | `logistics:view`（未发货 data=null） |
| SYSTEM | 物流状态同步（模拟第三方回传） | `POST /api/v1/logistics/shipments/{order_no}/sync` | `logistics:sync` |
| SYSTEM | 自动确认收货（定时任务预留） | `POST /api/v1/orders/{order_no}/confirm`（SYSTEM 身份） | `order:confirm` |

MERCHANT 不直接持有物流权限：发货经 order-service 以 SYSTEM 内部身份创建物流单
（`logistics:create` 仅装配 SYSTEM）。

## 二、物流单状态

`CREATED → SHIPPED → IN_TRANSIT → DELIVERED`（ShipmentStateMachine）

- 创建即 `SHIPPED`（商家已发货）
- `sync` 依次推进：SHIPPED → IN_TRANSIT → DELIVERED；重复同步同状态幂等（不报错、
  不重复写）；回退（如 DELIVERED → IN_TRANSIT）→ 409；非法跳转 → 409；终态再 sync → 幂等返回

## 三、发货（POST /api/v1/orders/{order_no}/ship）

时序（先建物流单、后迁移状态，失败可重试）：

1. 校验：订单存在、MERCHANT 只能操作自己商户的订单（merchant_id 防御校验）
2. **仅 PENDING_SHIPMENT 可发货**（OrderStateMachine：其他状态 → 409）
3. **调 logistics-service 创建物流单**：`POST /api/v1/internal/shipments`
   （carrier/tracking_no 各 1-64；物流单号唯一；order_no 唯一）
   - 物流单已存在（重复发货）→ 幂等返回，不重复创建
   - 下游失败（503）→ 整体失败回滚，**不推进订单状态**（可安全重试）
4. 物流单创建成功后，同事务内：状态迁移 SHIPPED + **记录 shipped_at** +
   写 OrderShipped Outbox 事件（payload 含 order_no / merchant_id / carrier /
   tracking_no / shipped_at / items）
5. Outbox Relay 发布 `order.shipped` 队列 → inventory-service 消费：
   逐 SKU confirm 预占（RESERVED → CONFIRMED，locked 减 sold 增），biz_key 幂等

重复发货幂等：物流单已建 → 幂等返回；状态已 SHIPPED → 状态机幂等返回
（不重复写状态日志、不重复发 OrderShipped）。

## 四、物流查询

- BUYER：`GET /api/v1/logistics/shipments/{order_no}` —— 经 order-service 验证
  订单归属（只能查自己的订单，他人订单 403）；未发货 → 404
- 订单详情聚合：`GET /api/v1/orders/{order_no}` 返回 `shipped_at` +
  `shipment`（物流公司/单号/状态/发货时间）；未发货 shipment=null；
  logistics 下游不可用时**降级 null 不阻塞订单查询**（warning 日志）

## 五、确认收货（POST /api/v1/orders/{order_no}/confirm）

- **仅 SHIPPED 可确认收货**（OrderStateMachine：其他状态 → 409）；
  SHIPPED → COMPLETED，记录 completed_at
- BUYER 只能确认自己的订单（403 越权）；重复确认幂等
- SYSTEM（`order:confirm`）可自动确认（定时任务预留，本阶段未实现调度）

## 六、事件链路

```
order-service: ship() ──同事务──> outbox_events(OrderShipped, PENDING)
        │
        ├─ Outbox Relay 轮询 ──> RabbitMQ order.shipped（直连队列）
        │
        └─ inventory-service 消费者：confirm 预占（幂等）→ locked→sold
```

| 层 | 幂等键 | 机制 |
|---|---|---|
| 物流单创建 | `logistics_shipments.order_no` 唯一 | 预查幂等返回 + 唯一约束兜底（并发 IntegrityError → 回滚重查） |
| 发货状态 | 订单状态机 | 已 SHIPPED 再发货直接返回，状态日志不重复、事件不重复发 |
| 库存扣减 | `biz_key = order_no + sku_id + confirm` | 预查拦截 + 唯一约束兜底；重复投递不重复扣减 |
| 事件消费 | Redis `inventory:consumed:<event_id>` | RabbitMQConsumer 幂等去重（已处理直接 ack） |

## 七、验收（F06 发货 / F07 确认收货）

1. 仅 PENDING_SHIPMENT 可发货，非法状态 409
2. 重复发货幂等（重复点两次 / 并发）——物流单一条、状态日志一条、事件一条
3. 发货记录 shipped_at；订单查询可见物流信息（shipped_at + shipment）
4. OrderShipped 事件送达并驱动库存确认扣减（locked → sold）
5. 仅 SHIPPED 可确认收货；BUYER 只能确认自己的订单；重复确认幂等
6. SYSTEM 物流状态同步幂等推进（重复同步不报错）

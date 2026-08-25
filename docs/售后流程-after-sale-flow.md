# 售后流程文档（After-Sale Flow）

> 阶段18 审计：本文档基于 `services/after-sale-service` 实际代码（`domain/after_sale_state_machine.py`、`domain/constants.py`、`application/after_sale_service.py`、`scheduler.py`）与 F09 验收用例实际验证的流转事实。

## 1. 售后类型与可申请前提（代码事实）

| 类型 | 常量 | 订单状态前提 | 说明 |
|---|---|---|---|
| 仅退款 | `REFUND_ONLY` | 订单 `PENDING_SHIPMENT`（待发货，未发货） | 审核通过即退款，无退货物流环节 |
| 退货退款 | `RETURN_REFUND` | 订单 `SHIPPED` 或 `COMPLETED`（已发货/已确认收货） | 审核→买家填退货物流→商家确认收货→退款 |

## 2. 状态机（`after_sale_state_machine.py` 实际状态）

```
                     ┌──────────────┐
   申请(BUYER) ────▶ │ PENDING_REVIEW│ ──审核驳回(MERCHANT)──▶ REVIEW_REJECTED（终态，可重新申请）
                     └──────┬───────┘
                    审核通过(MERCHANT)
                            │
             ┌──────────────┴──────────────┐
             ▼ (REFUND_ONLY)               ▼ (RETURN_REFUND)
        立即触发退款                     REVIEW_PASSED
             │                              │ 买家填退货物流(BUYER)
             ▼                              ▼
        REFUNDING（退款执行中）        RETURN_SHIPPED
             │                              │ 商家确认收货(MERCHANT) → 触发退款
             └──────────────┬───────────────┘
                            ▼
                       REFUNDING（退款执行中）
                            │ 退款成功（异步，payment-service）
                            ▼
                       COMPLETED（终态）
```

| 状态 | 含义 |
|---|---|
| `PENDING_REVIEW` | 待商家审核 |
| `REVIEW_PASSED` | 审核通过（仅退款直接进入退款；退货退款等买家填物流） |
| `REVIEW_REJECTED` | 审核驳回（终态，可重新申请） |
| `RETURN_SHIPPED` | 买家已填退货物流（仅退货退款） |
| `REFUNDING` | 退款执行中（订单已 REFUNDING，等待退款成功） |
| `COMPLETED` | 退款完成（终态） |

- 操作者常量：`OPERATOR_USER`（买家）/ `OPERATOR_MERCHANT`（商家）/ `OPERATOR_SYSTEM`（系统异步）。
- 终态集合：`{REVIEW_REJECTED, COMPLETED}`；活动态集合：`{PENDING_REVIEW, REVIEW_PASSED, RETURN_SHIPPED, REFUNDING}`。

## 3. 全流程（与 F09 验收用例一致）

### 3.1 仅退款（REFUND_ONLY）

1. **申请**：BUYER `POST /api/v1/after-sales`（`after_sale:create`），订单须为 `PENDING_SHIPMENT` → 售后 `PENDING_REVIEW`。
2. **审核**：MERCHANT `POST /api/v1/after-sales/{no}/review`（`after_sale:audit`，仅本商户可审核，跨商户 403/404）。
   - 驳回 → `REVIEW_REJECTED`（终态）。
   - 通过 → **立即调用 payment-service 内部退款**（`POST /api/v1/internal/payments/refund`，SYSTEM），售后进 `REFUNDING`；同时订单侧由 order-service 内部端点标记 `REFUNDING`。
3. **退款完成**：payment 退款成功 → outbox 发 `RefundCompleted` → `refund.completed` 队列 → order-service 消费 → 订单 `CLOSED`；after-sale 售后 `COMPLETED`。
4. **库存**：未发货 → 释放预占（locked→available，同订单取消路径），无 sold 变动。

### 3.2 退货退款（RETURN_REFUND）

1. **申请**：BUYER 申请（`after_sale:create`），订单须为 `SHIPPED`/`COMPLETED`，携带商品明细（order_item_no + quantity）。
2. **审核**：MERCHANT `review` 通过 → `REVIEW_PASSED`。
3. **填退货物流**：BUYER `POST /api/v1/after-sales/{no}/return-ship`（`after_sale:return_ship`）→ `RETURN_SHIPPED`。
4. **确认收货**：MERCHANT `POST /api/v1/after-sales/{no}/receive`（`after_sale:receive`）→ **触发退款**（同仅退款路径），售后 `REFUNDING`；重复 receive **幂等**（不产生第二条退款）。
5. **退款完成**：订单 `CLOSED`、售后 `COMPLETED`。
6. **库存回补**：`after_sale.inventory_refund` 事件 → inventory-service 消费 → `sold→available` 回补（inventory_log `op_type='REFUND'`，`biz_no=after_sale_no`，唯一）。

### 3.3 退款失败重试（系统级）

- `scheduler.py` 的 `AfterSaleRefundScheduler`（线程 `after-sale-refund-scheduler`，SYSTEM 身份 uid=999）：定期扫描 `REFUNDING` 且退款未成功的售后单，重试调用退款接口；重试延迟 `refund_retry_delay_seconds`（默认 300s），轮询间隔 `job_interval_seconds`（默认 60s）。
- 另有内部端点 `POST /api/v1/internal/after-sales/refund-retry`（`payment:refund`，SYSTEM）可手动触发重试。

## 4. 消息与事件（代码事实）

| 事件 | 队列 | 发布方（outbox relay） | 消费方 |
|---|---|---|---|
| `RefundCompleted` | `refund.completed` | after-sale-service relay（routing_by_type 映射） | order-service（订单 → CLOSED） |
| `after_sale.inventory_refund` | `after_sale.inventory_refund` | after-sale-service relay（routing_by_type 映射） | inventory-service（库存 sold→available 回补） |

## 5. 幂等与一致性保障（F09 实测验证）

- **重复退款不重复**：`payment_refunds.after_sale_no` 唯一约束（迁移 `uk_payment_refunds_aftersale`）；F09 断言退款记录恰 1 条。
- **库存回补不重复**：inventory_log `(sku_id, op_type='REFUND', biz_no=after_sale_no)` 唯一；F09 断言恰 1 条。
- **重复 receive 幂等**：F09 重复调用 receive 后仍各恰 1 条。
- **事件消费幂等**：Redis 幂等键（前缀见 [docs/一致性-consistency.md](一致性-consistency.md)）。
- 订单状态：售后触发时订单由 SYSTEM 内部端点标记 `REFUNDING`（仅 SYSTEM 可调），退款完成后事件推进至 `CLOSED`；中途取消/关闭路径不冲突（状态机约束）。

## 6. 数据表（after_sale_db）

- `after_sales`：售后单（after_sale_no 唯一；type/status/reason/refund_amount/审核信息/退货物流信息/return_shipped_at 等）。
- `after_sale_items`：售后商品明细（order_item_no 逻辑引用 order_items.item_no；quantity；迁移显式外键 `fk_aftersale_items_sale`）。
- `after_sale_logs`：售后状态流转日志（after_sale_id → after_sales.id 外键；操作者 OPERATOR_*）。
- 关联库：退款记录在 payment_db.payment_refunds（`after_sale_no` 关联、唯一）；库存回补流水在 inventory_db.inventory_log（`biz_no=after_sale_no`）。

> 表结构与字段明细见 [docs/数据库-database.md](数据库-database.md)、[docs/ER图-er-diagram.md](ER图-er-diagram.md)；验收见 [docs/验收报告-acceptance-report.md](验收报告-acceptance-report.md) F09。

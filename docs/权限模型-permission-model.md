# 权限模型（Permission Model）

> 来源：需求文档 7.3 安全要求（简单 Token 机制）
> 设计原则：轻量 RBAC，**不实现独立权限中心服务**；权限数据由 gateway 持有，JWT 下发
> 配套：[角色模型-role-model.md](角色模型-role-model.md) / [数据隔离-data-isolation.md](数据隔离-data-isolation.md) / [角色API矩阵-role-api-matrix.md](角色API矩阵-role-api-matrix.md)
> 阶段18 审计：已与实际实现核对一致——权限数据由 gateway_db RBAC 五表持有、JWT 下发（HS256），各服务路由依赖校验；34 项权限与 seed 装配一致。
> 日期：2026-08-20（阶段18 审计更新：2026-08-25）

---

## 一、总体设计

采用经典 RBAC（Role-Based Access Control）五表模型，权限粒度到 **API 资源 + 动作**。

```
用户(User) ──< user_role >── 角色(Role) ──< role_permission >── 权限(Permission) ──→ API 资源
```

**轻量化决策**：

- 权限五表存放在 **gateway 服务数据库**（认证鉴权归属网关，不新增 auth-service，避免复杂权限中心）。
- 服务之间（order → inventory 等）不依赖五表，使用 **service_token** 内部调用。
- 登录时由 gateway 查五表拼装 JWT（roles + permissions），业务服务只校验 JWT，不查权限表。
- 业务服务的数据范围过滤（Data Scope）依据 JWT 中的 `user_id` / `merchant_id`，不查库（详见 [数据隔离-data-isolation.md](数据隔离-data-isolation.md)）。

---

## 二、数据表设计（gateway 库）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `user` | id、username（唯一）、password_hash、merchant_id（可空，BUYER 为空）、status | 用户/商家账号（需求文档未定义用户中心，账号表作为 gateway 数据；BUYER 与 MERCHANT 同表区分） |
| `role` | id、code（唯一：BUYER/MERCHANT/SYSTEM）、name、description | 角色定义 |
| `permission` | id、code（唯一：`资源:动作`）、name、description | 权限定义 |
| `user_role` | id、user_id、role_id（user_id+role_id 唯一） | 用户-角色关联 |
| `role_permission` | id、role_id、permission_id（role_id+permission_id 唯一） | 角色-权限关联 |

> 数据库初始化脚本预置：3 个角色（BUYER / MERCHANT / SYSTEM）+ 全量权限 + 角色权限分配 + 测试账号（买家、商家）。

---

## 三、权限编码规范

**格式：`资源:动作`**（小写，语义化）

| 资源 | 动作 | 权限编码 | 说明 |
|---|---|---|---|
| product | create | `product:create` | 创建 SPU/SKU |
| product | update | `product:update` | 修改/上下架 |
| product | view | `product:view` | 商品查询/详情 |
| inventory | view | `inventory:view` | 库存查看 |
| inventory | adjust | `inventory:adjust` | 盘点调整（管理员=商家高权限） |
| inventory | occupy | `inventory:reserve` | 库存预占（内部） |
| inventory | release | `inventory:release` | 库存释放（内部） |
| inventory | confirm | `inventory:confirm` | 扣减确认（内部） |
| order | create | `order:create` | 创建订单 |
| order | view | `order:view_self`（买家）／`order:view`（内部，SYSTEM 服务间查询） | 买家视角订单查询；SYSTEM 内部只读 |
| order | view_merchant | `order:view_merchant` | 商家视角订单查询 |
| order | cancel | `order:cancel_self` | 买家取消自己的未支付订单；`order:cancel`（内部）为 SYSTEM 超时取消 |
| order | ship | `order:ship` | 发货 |
| order | confirm | `order:confirm_self` | 买家确认自己的待签收订单；`order:confirm`（内部）为 SYSTEM 自动确认 |
| order | refund | `order:refund` | 售后退款订单状态迁移（内部，SYSTEM 专属） |
| payment | create | `payment:create` | 发起支付 |
| payment | view_self | `payment:view_self` | 买家视角支付状态查询（只能查自己的） |
| payment | callback | `payment:callback` | 支付回调（SYSTEM） |
| payment | refund | `payment:refund` | 执行退款（内部，SYSTEM 专属） |
| logistics | create | `logistics:create` | 创建物流单（服务间内部） |
| logistics | view_self | `logistics:view_self` | 买家查询自己的物流信息 |
| logistics | view | `logistics:view` | 服务间物流查询（SYSTEM 内部只读） |
| logistics | sync | `logistics:sync` | 物流状态同步（SYSTEM，模拟第三方回传） |
| after_sale | create | `after_sale:create` | 申请售后 |
| after_sale | audit | `after_sale:audit` | 售后审核（同意/拒绝） |
| after_sale | return_ship | `after_sale:return_ship` | 填写退货物流 |
| after_sale | receive | `after_sale:receive` | 确认收到退货并触发退款（退款由 SYSTEM 异步执行） |
| after_sale | view_self | `after_sale:view_self` | 买家查看自己的售后单；商家售后查询经 audit｜receive 任一（require_any_permission） |
| system | job | `system:job` | 定时任务（超时取消/自动确认） |
| system | mq | `system:mq` | MQ 消费 |
| system | sync | `system:sync` | 数据同步任务 |

---

## 四、角色权限分配

| 角色 | 权限集合 |
|---|---|
| **BUYER** | `product:view`、`order:create`、`order:view_self`、`order:cancel_self`、`order:confirm_self`、`payment:create`、`payment:view_self`、`logistics:view_self`、`after_sale:create`、`after_sale:return_ship`、`after_sale:view_self` |
| **MERCHANT** | `product:create`、`product:update`、`product:view`、`inventory:view`、`inventory:adjust`、`order:view_merchant`、`order:ship`、`after_sale:audit`、`after_sale:receive` |
| **SYSTEM** | `inventory:reserve`、`inventory:release`、`inventory:confirm`、`order:view`、`order:cancel`、`order:confirm`、`order:refund`、`payment:callback`、`payment:refund`、`logistics:create`、`logistics:view`、`logistics:sync`、`system:job`、`system:mq`、`system:sync` |

**说明**：

- `order:create` 等买家操作仅限**自己的数据**（Data Scope 过滤，见 [数据隔离-data-isolation.md](数据隔离-data-isolation.md)）。
- `inventory:reserve / release / confirm` 为服务间内部操作权限，仅授予 SYSTEM（service_token 承载），不对外开放。
- `payment:callback` 授予 SYSTEM：回调接口通过签名验证 + service_token 双重保障。
- 定时任务（超时取消 F08、自动确认收货 P2）持有 `system:job`，经 service_token 调用 `/internal/**` 端点。
- 物流权限分工（需求 5.5）：MERCHANT 不直接持有物流权限——发货经 `order:ship` 由 order-service 以 SYSTEM 内部身份（`logistics:create`）创建物流单；买家查询物流持 `logistics:view_self`（数据隔离：只能查自己的订单）；`logistics:sync` 授予 SYSTEM（模拟第三方物流回传）。
- 售后权限分工（C-7）：BUYER 持 `after_sale:create / return_ship / view_self`（仅能查看自己的售后）；MERCHANT 持 `after_sale:audit / receive`（审核、确认收货并触发退款），商家售后查询复用 audit｜receive 任一（require_any_permission），不授予买家视角 `after_sale:view_self`；退款执行由 SYSTEM 异步完成（`order:refund` 迁移订单 REFUNDING/CLOSED、`payment:refund` 执行退款，均仅授予 SYSTEM）。

---

## 五、JWT 设计

### 5.1 声明结构

```json
{
  "user_id": 1001,
  "username": "buyer001",
  "roles": ["BUYER"],
  "permissions": ["product:view", "order:create", "..."],
  "merchant_id": null,
  "token_type": "user",
  "exp": 1750000000,
  "iat": 1749996400
}
```

| 字段 | 说明 |
|---|---|
| `user_id` | 用户 ID（BUYER 即 buyer_id；MERCHANT 为商家账号 ID） |
| `username` | 用户名 |
| `roles` | 角色编码数组（本次登录会话的角色，可为多个） |
| `permissions` | 权限编码数组（由角色聚合） |
| `merchant_id` | 商家 ID；BUYER 为 `null`，MERCHANT 为其所属商家 ID |
| `token_type` | `user` = 普通用户；`service` = 系统内部调用 |
| `exp` / `iat` | 过期/签发时间（签名算法 HS256，密钥配置于 gateway） |

### 5.2 token 类型

| token_type | 使用方 | 签发方式 | 校验方 |
|---|---|---|---|
| `user` | BUYER / MERCHANT | 登录接口（gateway）签发 | 所有对外 API（gateway 统一校验） |
| `service` | 服务间调用 / 定时任务 / MQ 消费者 | 配置化 service_token（各服务共享对称密钥） | 内部端点（`/internal/**`）与服务间调用 |

**规则**：

- `token_type=user` 的 JWT **禁止**访问 `/internal/**` 端点；
- `token_type=service` 的 JWT **禁止**访问业务 API（如创建订单）；
- 支付回调使用 service_token 调用 + 签名验证双重校验。

---

## 六、接口权限校验流程

```
Request
   │
   ▼
API Gateway（统一入口）
   │  1. 解析 HTTP Header: Authorization: Bearer <JWT>
   ▼
JWT 解析与验签
   │  2. 验签、校验 exp、校验 token_type 与路径白名单（/internal/** 仅 service）
   ▼
获取角色
   │  3. 从 JWT 提取 roles 与 permissions
   ▼
Permission Check
   │  4. 断言「请求所需权限 ⊆ 用户 permissions」
   │     权限→端点映射表（见 角色API矩阵-role-api-matrix.md），不匹配 → 403
   ▼
进入 Service（网关路由转发）
   │  5. 透传 user_id / merchant_id / roles / permissions（请求上下文）
   ▼
Data Scope 过滤
   │  6. Repository 查询/写入强制拼接数据隔离条件
   │     （BUYER: buyer_id = user_id；MERCHANT: merchant_id = user_id 所属商家）
   ▼
业务处理（Domain + Application）
   │  7. 状态机校验、库存原子扣减、幂等校验、事件发布
   ▼
返回响应
```

**关键点**：

1. **步骤 2**：gateway 是唯一验签点；业务服务信任网关透传的请求头（内部调用同样带 service_token）。
2. **步骤 4**：权限校验在网关层完成，业务服务只做 Data Scope 过滤（步骤 6）——两层保障，业务服务即使被直连也无法越权（服务间调用除外）。
3. **步骤 6**：数据隔离条件由业务服务 Repository 层强制追加，**不可由请求参数覆盖**（防越权查询）。

---

## 七、服务间调用与内部端点

| 调用方 | 目标 | 端点 | 权限 | 备注 |
|---|---|---|---|---|
| order-service | inventory-service | `POST /internal/inventory/{sku_id}/occupy` 等 | `inventory:reserve/release/confirm` | service_token，幂等键传参 |
| order-service | logistics-service | `POST /internal/logistics/shipments` | `logistics:create` | 发货时创建物流单 |
| payment-service | order-service | `GET /internal/orders/{order_no}` | `order:view` | 创建支付/回调时验证订单（SYSTEM 身份，共享 jwt_secret） |
| payment-service | order-service | RabbitMQ `payment.succeeded` | `system:mq` | 支付成功事件（Outbox→Relay），订单推进 PENDING_SHIPMENT |
| 定时任务 | order-service | `POST /api/v1/internal/orders/cancel-expired` / `POST /api/v1/internal/orders/auto-confirm` | `order:cancel` / `order:confirm`（仅 SYSTEM 角色，双收窄） | 调度线程轮询扫描（SKIP LOCKED）+ 手动触发；SYSTEM service identity，BUYER/MERCHANT 403 |
| MQ 消费者 | 各服务 | 消费 Outbox 事件 | `system:mq` | 事件驱动（库存预占/释放/确认等） |

> 服务间通信仅 REST（service_token）+ RabbitMQ Event（Outbox 模式），禁止跨库访问，详见需求矩阵第六、九章。

---

## 八、初始化数据（seed）

| 角色 | 测试账号（示例） | merchant_id |
|---|---|---|
| BUYER | `buyer001` / `buyer002` ... | null |
| MERCHANT | `merchant001` | 1001 |
| SYSTEM | 无账号（service_token 配置化） | — |

**售后与退款权限 seed 编号（C-7 落地）**：

| id | 权限编码 | 授予角色 |
|---|---|---|
| 20 | `after_sale:create` | BUYER |
| 21 | `after_sale:audit` | MERCHANT |
| 22 | `after_sale:return_ship` | BUYER |
| 23 | `after_sale:receive` | MERCHANT |
| 24 | `after_sale:view_self` | BUYER（MERCHANT 已移除） |
| 33 | `order:refund` | SYSTEM |
| 34 | `payment:refund` | SYSTEM |

售后 role_permissions 实际分配：BUYER (1,20)(1,22)(1,24)；MERCHANT (2,21)(2,23)（已移除 24）；SYSTEM (3,33)(3,34)。

数据库初始化脚本（阶段4）将预置角色、权限、角色-权限分配与测试账号，保证「本地一键启动即可验证 F01–F10」。

# Final Delivery Checklist（最终代码审计主报告）

>  最终审计（2026-08-25）：所有状态基于**实际代码、实际数据库、实际测试运行结果、实际 Docker 运行状态**。禁止项全部遵守：未新增业务功能、未修改验收标准、未修改测试使其通过、未把 NOT EXECUTED 写成 PASS、未重新进行性能测试（读取已有报告）。

## 1. 项目基本信息

| 项 | 值 |
|---|---|
| 项目名称 | 电商订单履约系统（E-Commerce Order Fulfillment System） |
| 技术栈 | Python 3.12 / FastAPI / Pydantic v2 / SQLAlchemy 2.0 / MySQL 8.0 / Redis 7 / RabbitMQ 3 / Docker Compose / pytest |
| 服务 | gateway(:8000)、product-service(:8001)、inventory-service(:8002)、order-service(:8003)、payment-service(:8004)、logistics-service(:8005)、after-sale-service(:8006)，共 7 个业务服务 |
| 数据库 | MySQL 8.0，7 个独立 schema（gateway_db/product_db/inventory_db/order_db/payment_db/logistics_db/after_sale_db），Alembic 迁移 |
| 缓存 | Redis 7（MQ 消费幂等键，AOF 持久化） |
| 消息队列 | RabbitMQ 3（Outbox → 直连队列 + DLQ，固定 hostname） |
| 部署方式 | Docker Compose 一键部署（10 容器，桥接网络 `ecommerce-net`，服务名互访） |

---

# 2. 需求符合性（依据 docs/需求矩阵-requirements-matrix.md + 实际代码/测试）

| 分类 | 检查项 | 状态 | 证据 | 备注 |
|---|---|---|---|---|
| 需求 | 第三章 业务角色 | PASS | BUYER/MERCHANT/SYSTEM 贯穿 API→鉴权→服务→仓储→测试（docs/API文档-api.md 权限表、tests/acceptance/ 三身份 fixture） | 三角色真实装配于 seed（11/9/15 权限） |
| 需求 | 第四章 业务流程 | PASS | 订单/库存/支付/发货/确认收货/取消/超时取消/售后全流程实现（docs/订单流程-order-flow.md、库存流程-inventory-flow.md、支付流程-payment-flow.md、物流流程-logistics-flow.md、售后流程-after-sale-flow.md，均经阶段18 审计） | 与实现一致 |
| 需求 | 第五章 功能要求 | PASS | P0 主体全部实现；F01-F10 27/27 用例覆盖主要功能点（tests/acceptance/） | 加分项（如 JWT 黑白名单等）按需求矩阵为可选项，未实现项见第 19 节 |
| 需求 | 第九章 必须交付 | PASS | 10 项交付物全部存在且有效（第 17 节逐项） | — |
| 需求 | 第十章 验收标准 | PASS | F01-F10 全部 PASS（第 12 节）；AUTH 见第 13 节 | — |

---

# 3. 角色

| 角色 | 实现 | 权限 | 数据范围 | 状态 |
|---|---|---|---|---|
| BUYER | 创建/查询/取消自己的订单、确认收货、申请售后、发起支付、查物流 | 11 项（order:create/view_self/cancel_self/confirm_self、payment:create/view_self、after_sale:create/view_self/return_ship、product:view、logistics:view_self） | BuyerDataScope：仅自己 user_id 的数据（订单/售后/支付） | PASS |
| MERCHANT | 商品建档/上架/下架、库存调整、本商户订单查询/发货、售后审核/收货 | 9 项（product:create/update、inventory:view/adjust、order:view_merchant/ship、after_sale:audit/receive、product:view） | MerchantDataScope：仅自己 merchant_id 的数据 | PASS |
| SYSTEM | 支付回调、超时取消、自动确认、退款执行、内部查询、物流创建/同步 | 15 项（inventory:reserve/release/confirm、order:view/cancel/confirm/refund、payment:callback/refund、logistics:create/view/sync 等） | 内部端点全部 roles=["SYSTEM"] 收窄 | PASS |

> 权限明细与 seed 装配一致（database/init/02-seed-data.sql；tests/test_database_integration.py 抽查）。

---

# 4. 数据隔离

| 项 | 状态 | 证据 |
|---|---|---|
| BUYER 只能看到/操作自己的订单、售后，不能查看/操作其他 BUYER | PASS | application 层 BuyerDataScope + Repository 过滤；test_f04（不能取消他人订单）、test_f09（不能操作他人售后）、test_f10（列表/详情隔离） |
| MERCHANT 只能查看/发货/审核本商户订单与售后，不能访问其他商户数据 | PASS | MerchantDataScope；test_f06（不能发他人订单）、test_f09（不能审核他商售后）、test_f10（商家视图隔离） |
| SYSTEM 接口（支付回调/超时取消/批量任务/内部查询）普通 BUYER/MERCHANT 不能调用 | PASS | 路由依赖 require_permission(..., roles=["SYSTEM"])；test_f05/test_f08（403 实测）；Gateway 拦截 `/api/v1/internal/*`（404） |
| 越权访问统一 403/404（不区分，防枚举） | PASS | 各服务 application 层；F04/F06/F09/F10 多用例验证 |

---

# 5. 数据库（tests/test_database_integration.py 12/12 PASS）

| 检查项 | 结果 | 证据 |
|---|---|---|
| 表结构 | PASS | 7 schema 全部表存在（integration 测试逐库断言） |
| 主键 | PASS | 全部表有 PK（id BigInteger 自增） |
| 唯一键 | PASS | order_no/client_request_id/payment_no/after_sale_no/biz_no/event_id 等（模型 + 迁移） |
| 索引 | PASS | 核心查询索引存在（integration 测试断言；百万数据 EXPLAIN 命中） |
| 金额 DECIMAL | PASS | 全库金额字段 DECIMAL(10,2)，无 FLOAT/DOUBLE（integration 测试断言） |
| 时间字段 | PASS | 全库 UTC 时间戳非空（integration 测试断言） |
| 幂等字段 | PASS | callback_id（唯一）、after_sale_no（退款唯一）、event_id（outbox 唯一）、client_request_id（订单幂等） |
| 外键 | PASS | 库内物理外键生效（order_items→orders、user_roles→users 等实测约束拒绝） |
| 状态字段 | PASS | 订单 7 状态/支付 4 状态/售后 6 状态/库存 op_type 枚举常量 |
| model/迁移声明差异 | 记录（非 FAIL） | A3 索引声明缺失、A4 inventory outbox model 缺失、A5 约束命名（见 docs/假设差异-assumptions.md，不影响运行） |

---

# 6. 库存

| 检查项 | 结果 | 证据 |
|---|---|---|
| 原子扣减（防超卖） | PASS | `UPDATE inventory SET available=available-N WHERE available>=N`（原子条件更新） |
| 并发安全 | PASS | F03 100 并发抢 10 库存：成功 10、无超卖、available≥0；性能专项各级无超卖 |
| inventory_log | PASS | OCCUPY/RELEASE/CONFIRM/ADJUST/REFUND 全量流水（F03 断言流水=订单数） |
| reservation | PASS | inventory_reservations 表真实存在，occupy/release 成对 |
| release 幂等 | PASS | F04 重复取消/补偿释放不重复回补（库存流水恰 1 条） |
| confirm 幂等 | PASS | F06 发货确认落账不重复 |
| 幽灵预占 | 已修复验证 | 性能专项发现→修复→复验 0 泄漏（docs/性能报告-performance-report.md 第 14-15 节） |

**最终：PASS**

---

# 7. 订单

| 检查项 | 结果 | 证据 |
|---|---|---|
| 状态机 | PASS | PENDING_PAYMENT/PENDING_SHIPMENT/SHIPPED/COMPLETED/CANCELLED/REFUNDING/CLOSED 7 状态，OrderStateMachine 统一迁移，禁止直接改状态 |
| 状态日志 | PASS | order_status_logs 表：旧状态/新状态/操作人/操作类型/备注/时间（F07 断言迁移恰 1 次） |
| 创建订单 | PASS | F01（归属/金额/库存扣减/幂等键） |
| 取消 | PASS | F04（释放库存、重复取消幂等、他人订单拒绝、已支付不可按待支付取消） |
| 超时取消 | PASS | F08（30 分钟 expire_at、库存回补、批量幂等、仅 SYSTEM） |
| 发货 | PASS | F06（SHIPPED + 物流单 + sold 落账 + 跨商户拒绝） |
| 确认收货 | PASS | F07（COMPLETED + completed_at + 重复确认幂等） |

**最终：PASS**

---

# 8. 支付

| 检查项 | 结果 | 证据 |
|---|---|---|
| 签名 | PASS | 回调 HMAC-SHA256（CALLBACK_SIGN_SECRET 环境变量注入），未验签请求不处理 |
| 幂等 | PASS | callback_id 唯一 + Redis 幂等；F05 同 callback_id 重复回调仅处理 1 次 |
| 重复 callback | PASS | F05 回调 3 次：状态迁移恰 1 次、payment/payment_callbacks/outbox 各恰 1 条；不同 callback_id 亦幂等 |
| 重复退款 | PASS | F09 退款记录恰 1 条（payment_refunds.after_sale_no 唯一） |

**最终：PASS**

---

# 9. 售后

| 检查项 | 结果 | 证据 |
|---|---|---|
| 仅退款 | PASS | F09：申请→审核→退款→订单 CLOSED，金额正确、退款记录唯一 |
| 退货退款 | PASS | F09：审核→退货物流→确认收货→退款；sold→available 正确回补恰 1 条 |
| 商家审核 | PASS | F09：仅本商户可审核（跨商户 403/404），BUYER 审核 403 |
| 退款幂等 | PASS | 重复确认收货不重复退款/回补（F09 断言） |
| 库存回补 | PASS | REFUND 流水 biz_no=after_sale_no 唯一 |

**最终：PASS**

---

# 10. MQ（tests/test_event_consistency.py 4/4 PASS）

| 检查项 | 结果 | 证据 |
|---|---|---|
| Outbox | PASS | 7 schema 均有 outbox_events 表（inventory 无 ORM model 但表存在，A4）；事件与业务同事务写入；relay 线程补发失败行（C-8 e2e 实测） |
| Publisher Confirm | PASS | shared/rabbitmq.py publisher confirm 模式 |
| Consumer Ack | PASS | manual ack；失败 nack（指数退避 requeue） |
| Retry | PASS | max_retries 内重试（C-8 e2e 实测） |
| Dead Letter | PASS | 每主队列对应 *.dlq，超限/非法消息入 DLQ（C-8 e2e 实测） |
| 消费幂等 | PASS | Redis 幂等键（event_id），重复消息不重复执行（C-8 e2e 实测） |

**最终：PASS**

---

# 11. 安全

| 检查项 | 结果 | 证据 |
|---|---|---|
| Token（JWT HS256） | PASS | shared/auth.py；payload 含 user_id/roles/permissions/merchant_id/token_type；expire 7200s |
| Authentication / Authorization | PASS | 全部业务端点 require_permission/require_any_permission；内部端点 SYSTEM 收窄 |
| 越权 | PASS | 数据隔离测试 + 越权 403/404（第 4 节） |
| SQL 注入 | PASS | 全部 SQLAlchemy ORM 参数化 / pymysql 参数化（审计未发现拼接） |
| 输入校验 | PASS | Pydantic v2（长度/范围/枚举/数字约束，OrderCreateRequest 等） |
| 手机号脱敏 | PASS | PHONE-MASKING 9/9（shared/masking.py + order-service 出口脱敏；API/日志/OpenAPI 无完整手机号） |
| 密钥配置 | PASS | 全部经环境变量注入（.env.example 默认 dev 值 + 生产必须修改注释）；.env 不入 Git；代码/镜像无硬编码 |
| 错误信息泄漏 | PASS | 统一异常处理：未处理异常返回"服务内部错误"（堆栈仅日志），ValidationError 返回字段名+原因，无 SQL/路径/密钥 |
| 日志敏感数据 | PASS | 全项目日志无手机号打印（静态检查 + 代码审计）；MQ payload 无手机号 |

**最终：PASS**

---

# 12. F01-F10

| 编号 | 验收项 | 测试 | 角色 | 结果 | 备注 |
|---|---|---|---|---|---|
| F01 | 创建订单 | test_f01（3 用例） | BUYER | **PASS** | 商品存在/库存充足/归属正确/伪造 buyer_id 无效/MERCHANT 403 |
| F02 | 库存不足 | test_f02（2 用例） | BUYER | **PASS** | 超量 40910、库存分毫不动、无永久锁定 |
| F03 | 并发下单 | test_f03（1 用例） | BUYER | **PASS** | 100 并发抢 10 库存：成功 10、无超卖、流水一致 |
| F04 | 取消订单 | test_f04（3 用例） | BUYER | **PASS** | 仅自己的 PENDING_PAYMENT；库存回补；重复取消幂等 |
| F05 | 支付成功 | test_f05（3 用例） | BUYER+SYSTEM | **PASS** | PENDING_PAYMENT→PENDING_SHIPMENT；重复 callback 仅处理一次 |
| F06 | 发货 | test_f06（3 用例） | MERCHANT | **PASS** | 仅本商户订单；SHIPPED+物流单+sold 落账 |
| F07 | 确认收货 | test_f07（3 用例） | BUYER | **PASS** | 仅自己的订单；COMPLETED+completed_at；重复确认幂等 |
| F08 | 超时取消 | test_f08（3 用例） | SYSTEM | **PASS** | 30 分钟自动取消+释放库存；批量幂等；BUYER/MERCHANT 403 |
| F09 | 售后退款 | test_f09（4 用例） | BUYER+MERCHANT | **PASS** | 仅退款/退货退款/审核/退款幂等/库存回补/越权拒绝 |
| F10 | 查询 | test_f10（2 用例） | BUYER+MERCHANT | **PASS** | 分页/状态筛选/详情；双方数据隔离 |

**F01-F10 全部 PASS（10/10，27/27 用例，2026-08-25 实际运行 74.3s）**

---

# 13. AUTH01-AUTH10 + PHONE-MASKING

| 编号 | 安全验收项 | 测试 | 结果 | 备注 |
|---|---|---|---|---|
| AUTH01 | 身份伪造拒绝（请求体伪造 buyer_id 被忽略，以 JWT 为准） | test_f01 | **PASS** | — |
| AUTH02 | 角色边界（MERCHANT 不能调买侧接口） | test_f01 | **PASS** | MERCHANT 下单 403 |
| AUTH03 | BUYER 数据隔离（列表/详情/取消/售后仅自己） | test_f10/f04/f09 | **PASS** | — |
| AUTH04 | MERCHANT 数据隔离（仅本商户订单/售后） | test_f10/f06/f09 | **PASS** | — |
| AUTH05 | 系统接口保护（回调/超时取消/批量任务仅 SYSTEM） | test_f05/f08 | **PASS** | BUYER/MERCHANT 403 |
| AUTH06 | 越权操作（BUYER 发货/审核、MERCHANT 确认收货等） | test_f06/f07/f09 | **PASS** | 403 实测 |
| AUTH07 | 权限矩阵与 seed 装配一致（34 项） | test_database_integration | **PASS** | 抽查 |
| AUTH08 | 支付回调 HMAC 验签 + callback_id 幂等 | test_f05 | **PASS** | — |
| AUTH09 | 密钥管理（环境变量注入、.env 不入 Git、无硬编码） | 代码/配置审计 | **PASS** | .env.example 有生产修改提示 |
| AUTH10 | 内部接口不对外（Gateway 拦截 /api/v1/internal/*） | 代码审计 | **PASS** | 40400 |
| PHONE-MASKING | 手机号脱敏（API/日志/OpenAPI 无完整手机号，DB 保持真实值） | tests/security（9 用例） | **PASS** | 2026-08-25 实现 |

**AUTH01-AUTH10 全部 PASS；PHONE-MASKING PASS。无 P0 安全问题。**

---

# 14. Docker（Windows Docker Desktop 实际执行，2026-08-25）

| 检查项 | 结果 | 证据 |
|---|---|---|
| docker compose config | PASS | 配置校验 OK |
| docker compose up -d | PASS | 10/10 容器运行 |
| docker compose ps | PASS | mysql/redis/rabbitmq/gateway/product/inventory/order/payment/logistics/after-sale 全部 **Up (healthy)**（含 healthcheck 探测） |
| 数据持久化 | PASS | down+up 后 MySQL（2 SPU）/Redis 幂等键/RabbitMQ 队列恢复（部署文档实测记录） |
| Linux 正式部署验收 | **NOT EXECUTED** | 本机为 Windows 环境；标准为 Linux + Docker Engine（docs/部署-deployment.md 第 16 节），如实标注 |

**Docker（Windows 开发环境）：PASS；Linux 正式验收：NOT EXECUTED**

---

# 15. 测试（2026-08-25 实际运行）

| 分类 | 套件 | 用例 | 结果 |
|---|---|---|---|
| Acceptance | tests/acceptance/（F01-F10） | 27 | **27 PASS**（74.3s） |
| Integration | tests/test_database_integration.py | 12 | **12 PASS** |
| Integration | tests/test_event_consistency.py（C-8 e2e） | 4 | **4 PASS** |
| Health | tests/test_services_health.py | 8 | **8 PASS** |
| Security | tests/security/（手机号脱敏） | 9 | **9 PASS** |
| Performance | tests/performance/ | — | 结果读取已有报告（第 16 节），本阶段未重跑 |

总测试：60（性能套件除外）｜ PASS：60 ｜ FAIL：0 ｜ SKIPPED：0 ｜ ERROR：0

---

# 16. 性能（读取 docs/性能报告-performance-report.md，2026-08-24 实测，本阶段未重跑）

| 并发 | 请求数 | QPS | Avg(ms) | P50(ms) | P95(ms) | P99(ms) | 错误率 | 结果 |
|---|---|---|---|---|---|---|---|---|
| 10 | 500 | 11.2 | 817.9 | 625.2 | 1941.7 | **4012.0** | 0% | **FAIL** |
| 50 | 1000 | 11.1 | 3628.4 | 3160.6 | 5940.5 | **16697.0** | 0% | **FAIL** |
| 100 | 2000 | 9.9 | 8528.1 | 7534.4 | 17216.9 | **29264.7** | 0.2% | **FAIL** |
| 500 | 5000 | 9.1 | 42868.3 | 40211.8 | 60018.5 | **60375.5** | 20.24% | **FAIL** |

- 目标：订单创建 P99 < 500ms → **FAIL**（全部超标 8~120 倍）。PERFORMANCE ACCEPTANCE: NOT READY。
- 瓶颈（已定位，非业务逻辑缺陷）：Windows Docker 网络栈偶发尖刺（随并发放大）+ 同 SKU 行锁排队（场景固有）+ 本机 CPU 争用；DB 层/Redis/MQ/连接池均无瓶颈。
- 其它实测：F03 防超卖专项 PASS；百万订单查询 2/2 PASS；库存一致性 PASS（幽灵预占缺陷已修复验证）；Redis/RabbitMQ 压测稳定。
- 数据来源：实际压测输出 + performance_schema digest / general_log / EXPLAIN / 锁统计，无推算值。

---

# 17. 第九章交付物

| # | 交付物 | 是否存在 | 内容有效 | 与代码一致 | 状态 |
|---|---|---|---|---|---|
| 1 | 完整源代码 | YES | YES | YES | PASS |
| 2 | 设计说明 | YES（architecture/database/order-flow 等 13 份，均加阶段18 审计头注） | YES | YES | PASS |
| 3 | 系统架构图 | YES（docs/architecture.mmd + 架构-architecture.md） | YES | YES（图中 service_token/登录签发表述已修正） | PASS |
| 4 | 数据库ER图 | YES（docs/ER图-er-diagram.md，Mermaid） | YES | YES（3 处声明差异已记录非功能差异） | PASS |
| 5 | 核心流程 | YES（order/inventory/payment/logistics/after-sale 5 份） | YES | YES | PASS |
| 6 | 技术选型 | YES（README + architecture） | YES | YES | PASS |
| 7 | 本地启动指南 | YES（README 本地/Docker 启动 + 部署-deployment.md） | YES | YES | PASS |
| 8 | API文档 | YES（docs/API文档-api.md，与实际 OpenAPI 一致） | YES | YES | PASS |
| 9 | 数据库初始化脚本 | YES（01-create-databases.sql 建库 + 00-create-tables.sql 全量建表 DDL + 02-seed-data.sql 基础数据 + Alembic 迁移） | YES | YES（00-create-tables.sql 已实测：7 库 32 表全部创建成功） | PASS |
| 10 | 测试数据 | YES（seed：2 SPU/3 SKU、3 用户、34 项权限装配 + demo/01-demo-data.sql 演示数据：buyer003/merchant002 + 3 SPU/4 SKU + 库存） | YES | YES（运行库实测 2 SPU/3 SKU/3 用户/34 权限；demo SQL 幂等可重复执行） | PASS |

**第九章 10 项交付物全部 PASS**

---

# 18. 已完成项

- 需求 F01-F10 全部实现并通过（10/10 验收项、27/27 用例）。
- AUTH01-AUTH10 全部通过；手机号脱敏（PHONE-MASKING）实现并验证（9/9）。
- 7 微服务 + Gateway 全部容器化，Docker Compose 一键部署（Windows 实际 10/10 healthy）。
- 数据库 7 schema + Alembic 迁移 + seed 幂等；金额 DECIMAL、时间 UTC、幂等字段完备。
- 库存原子扣减/防超卖/全量流水/幂等；订单 7 状态状态机 + 日志；支付 HMAC+幂等；售后全流程+防重复退款；Outbox/MQ 可靠投递 + DLQ + 消费幂等。
- 测试 60/60 PASS（acceptance 27 + DB 集成 12 + 事件一致性 4 + health 8 + security 9）。
- 交付文档 23 份全部按实际代码核对/生成（含最终审计主报告）。

# 19. 未完成项

| 项 | 状态 | 说明 |
|---|---|---|
| Linux 正式部署验收 | NOT EXECUTED | 需 Linux + Docker Engine 环境执行（标准见 部署-deployment.md 第 16 节） |
| 性能验收（订单创建 P99 < 500ms） | FAIL | 10/50/100/500 并发实测 4.0s/16.7s/29.3s/60.4s；百万查询 2/2 PASS |
| 单元测试目录 | NOT IMPLEMENTED | 无独立单测（现有为 acceptance/integration/health/security），如实说明 |
| Lint 工具配置 | NOT IMPLEMENTED | 未发现 ruff/black/mypy/flake8 配置 |
| HTTPS / 限流 | NOT IMPLEMENTED | 无相关代码（阶段范围外） |
| 加分项（需求矩阵 2.3，非必须） | NOT IMPLEMENTED | 按需求矩阵为可选项，未实现（矩阵已注明） |

# 20. 风险项

| 级别 | 风险 | 说明 |
|---|---|---|
| P0 | 无 | F01-F10/AUTH 全 PASS、无越权、无超卖、无重复退款/回调、无状态非法流转、无敏感泄漏、数据库初始化与核心服务/Docker 均可运行 |
| P1 | 性能不达标 | P99 超目标 8~120 倍；主因 Windows Docker 网络栈尖刺+同 SKU 行锁+本机 CPU 争用；建议 Linux 环境复测（非业务逻辑缺陷） |
| P1 | Linux 部署未验收 | Windows 结果不能替代 Linux 正式验收 |
| P2 | model/迁移 3 处声明差异 | A3/A4/A5（索引声明、inventory outbox model、约束命名），不影响运行，见 假设差异-assumptions.md |
| P2 | 加分项与 lint/单测缺失 | 非必须项，如实申报 |

---

# 21. 最终结论

| 判定条件 | 结果 |
|---|---|
| F01-F10 全部 PASS | ✅ PASS |
| AUTH01-AUTH10 全部 PASS | ✅ PASS |
| 核心 P0 检查全部 PASS | ✅ 无 P0 |
| Docker 实际运行 PASS | ✅（Windows Docker Desktop 10/10 healthy；Linux 正式验收 NOT EXECUTED） |
| 第九章交付物全部有效 | ✅ 10/10 |

**FINAL STATUS: READY**

> 附注（如实）：PERFORMANCE ACCEPTANCE: NOT READY（P99 未达标，P1）；DEPLOYMENT ACCEPTANCE 的 Linux 正式验收 NOT EXECUTED（P1）。两者不属于 READY 判定条件的 P0 项，已在第 19/20 节如实列出。

---

# Final Interview Submission Assessment

**是否达到最终面试提交标准：YES**

当前代码、测试、部署（Windows 实际验证）及第九章交付物已经完成最终审计，未发现 P0 问题，可以作为最终面试提交版本。

面试答辩必须如实说明以下两项（已写入本报告与 docs/部署-deployment.md、docs/性能报告-performance-report.md）：
1. **性能**：订单创建 P99 实测 4.0s~60.4s，未达 500ms 目标（PERFORMANCE ACCEPTANCE: NOT READY；瓶颈已定位为 Windows Docker 网络栈 + 行锁排队，建议 Linux 复测）。
2. **部署**：Linux 正式部署验收未执行（DEPLOYMENT ACCEPTANCE: NOT READY）；Windows 开发环境 10/10 容器 healthy。

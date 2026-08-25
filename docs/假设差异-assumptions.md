# 假设与差异记录（Assumptions & Deviations）

> 阶段18 审计：本文档记录"实际代码 vs 设计文档/注释/验收标准"的全部已发现差异，以及"代码中不存在但文档或验收可能要求"的事项。**原则：代码有什么写什么；没有就写 NOT EXECUTED / 未发现**。

## 1. 设计实现差异（已定义未使用 / 与实现不符）

| # | 事项 | 实际代码事实 | 影响 |
|---|---|---|---|
| A1 | `require_service_token`（SERVICE_TOKEN 服务间令牌校验） | 定义于 `shared/auth.py`，**服务代码中未使用**；内部端点（支付回调/超时取消/批量任务/内部查询）全部以 SYSTEM 角色 JWT + `require_permission(..., roles=["SYSTEM"])` 鉴权 | 服务间认证实际为 JWT 体系；SERVICE_TOKEN 仅存在于配置项（`.env.example`/compose）未参与校验。无安全缺口（内部端点不对外暴露，Gateway 拦截 `/api/v1/internal/*`） |
| A2 | `SystemDataScope`（系统级数据范围类） | 定义于 `shared`，**服务代码未使用** | 无实际调用点；数据隔离由各服务 application 层 `BuyerDataScope`/`MerchantDataScope` 实现 |
| A3 | inventory 表索引 | 迁移 `7c4d8e9f2a1b3c5d` 创建了 `idx_inventory_merchant`，**ORM model `__table_args__` 未声明该索引** | 数据库实际有该索引（查询可用）；model 声明缺失（不一致，不影响运行） |
| A4 | inventory_db `outbox_events` 表 | 迁移 `a1b2c3d4e5f6` 创建了该表，**inventory-service 无对应 ORM model**（`models/__init__.py` 仅导出 Inventory/InventoryLog/InventoryReservation；其余含 outbox 的服务（order/payment/after-sale）均有 model） | inventory 的 outbox 事件（InventoryReleased 等）经 raw SQL/或未映射方式落库；表结构与其余服务一致 |
| A5 | payment_refunds 唯一约束命名 | 迁移显式命名 `uk_payment_refunds_aftersale`，**model 用 `unique=True` 未命名**（自动生成名称） | 约束存在且生效（F09 实测防重复退款）；名称在代码/迁移间不一致 |
| A6 | 手机号脱敏（已解决） | ~~注释声称脱敏但未实现~~ → **2026-08-25 已实现**：统一工具 `shared/masking.py::mask_phone`，order-service `_detail`/`_list_out` 出口脱敏（创建返回/列表/详情），数据库保持真实值，内部业务不受影响；9/9 测试（`tests/security/test_phone_masking.py`） | 已闭环（见 [安全验收报告-security-acceptance-report.md](安全验收报告-security-acceptance-report.md) 第 4 节 PHONE-MASKING） |
| A7 | after_sales.type 注释 | 迁移中 comment 与最终代码常量存在文字出入（`REFUND_ONLY`/`RETURN_REFUND` 语义一致，仅注释文字差异） | 无功能影响 |
| A8 | 根目录空文件 `=2.0` | 项目根存在一个名为 `=2.0` 的空文件（疑似命令误重定向产物） | 无内容、无引用；建议删除（未删除：本阶段禁止改动，仅记录） |

## 2. 未实现 / 未发现事项（如实记录）

| # | 事项 | 现状 |
|---|---|---|
| N1 | 单元测试（独立于 acceptance 的 tests/ 单测） | **未发现**；现有测试为 acceptance（27 用例）/ 性能 / 健康 / 数据库集成 / 事件一致性（e2e） |
| N2 | 独立安全测试目录 `tests/security/` | **2026-08-25 已建立**（`tests/security/test_phone_masking.py`，9 用例，复用 acceptance 真实环境 fixture）；AUTH01-AUTH10 其余项仍由 acceptance 用例 + 代码审计覆盖（见 [安全验收报告-security-acceptance-report.md](安全验收报告-security-acceptance-report.md)） |
| N3 | HTTPS / TLS | **未实现**（容器内网部署，未配置证书） |
| N4 | 限流（Rate Limiting） | **未发现**相关代码 |
| N5 | Lint / 格式化工具配置 | **未发现** ruff/black/mypy/flake8/isort 配置（`pyproject.toml` 中无相关段） |
| N6 | Linux 正式部署验收 | **NOT EXECUTED**（本机 Windows 环境；见 [部署-deployment.md](部署-deployment.md) 第 16 节）→ DEPLOYMENT ACCEPTANCE: NOT READY |
| N7 | 性能验收（P99 < 500ms） | **FAIL**（C10=4012ms … C500=60376ms；见 [性能报告-performance-report.md](性能报告-performance-report.md)）→ PERFORMANCE ACCEPTANCE: NOT READY |
| N8 | 用户密码 / 登录注册接口 | **不存在**（无注册/登录 HTTP 接口；token 服务端签发，无密码哈希存储） |

## 3. 依赖假设（按实际代码确认，非推测）

- 订单/库存/支付/物流/售后均为真实落库 + 事件驱动；验收测试使用真实基础设施（MySQL/Redis/RabbitMQ 容器），未 mock 核心业务。
- 鉴权依赖事实：单权限端点 `require_permission`；多权限端点 `require_any_permission`（order/payment/after-sale 各自 `api/deps.py` 内实现）。
- 并发与幂等事实：库存原子 `UPDATE ... WHERE available >= x` + 预留表；支付回调 HMAC + callback_id 幂等；MQ 消费 Redis 幂等键 + Outbox relay + DLQ；详见 [一致性-consistency.md](一致性-consistency.md)。
- 金额字段一律 DECIMAL（数据库集成测试断言无 FLOAT）；时间一律 UTC 落库（测试断言非空 + UTC）。

## 4. 文档→代码核对结论

- 已核对一致：`架构-architecture.md` 服务划分与端口、`数据库-database.md`/`ER图-er-diagram.md` 表结构（除 A3/A4/A5 差异）、`权限模型-permission-model.md` 权限矩阵（34 项与 seed 一致）、`订单流程-order-flow.md` 状态机（7 状态）、`库存流程-inventory-flow.md`（原子扣减/防超卖）、`一致性-consistency.md`（Outbox/relay/consumer/DLQ/幂等）、`支付流程-payment-flow.md`/`物流流程-logistics-flow.md`、`部署-deployment.md`（10 容器 compose 事实）。
- 已更新/重写：`README.md`（原为阶段 3 骨架版本，已重写）、`验收报告-acceptance-report.md`（补 Final Acceptance Status 与最新运行结果）、新增 `测试-testing.md`/`API文档-api.md`/`售后流程-after-sale-flow.md`/`安全验收报告-security-acceptance-report.md`/`最终交付清单-final-delivery-checklist.md`。

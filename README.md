# 电商订单履约系统（E-Commerce Order Fulfillment System）

基于 **Python 3.12 + FastAPI + MySQL 8 + Redis + RabbitMQ** 的微服务订单履约系统：7 个微服务（含 API 网关）全部容器化，Docker Compose 一键部署。

## 1. 项目介绍

覆盖完整订单履约链路：商品建档/上架 → 库存管理（原子扣减、防超卖）→ 下单（预占库存）→ 支付（HMAC 签名回调、幂等）→ 发货 → 确认收货 → 超时自动取消/自动确认 → 售后退款（仅退款/退货退款）。基于 Outbox + RabbitMQ 保证跨服务最终一致性，JWT + 角色权限 + 数据隔离保证安全。

## 2. 技术栈

| 层 | 选型 |
|---|---|
| 语言/框架 | Python 3.12 / FastAPI / Pydantic v2 / SQLAlchemy 2.0 |
| 数据库 | MySQL 8.0（7 个业务库，Alembic 迁移） |
| 缓存/幂等 | Redis 7（MQ 消费幂等键，AOF 持久化） |
| 消息 | RabbitMQ 3（Outbox → 直连队列 + DLQ） |
| 部署 | Docker / Docker Compose（10 容器，桥接网络服务名互访） |
| 测试 | pytest（acceptance/性能/健康/数据库集成/事件一致性 e2e） |

## 3. 系统架构

```
                         ┌──────────────┐
   外部客户端(8000) ───▶ │   Gateway    │  API 网关：认证透传 / 反向代理 / 统一请求ID
                         └──────┬───────┘
              ┌─────────────────┼──────────────────┐──────────────┐
              ▼                 ▼                  ▼              ▼
   ┌────────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
   │ Product Service│  │Inventory Svc │  │ Order Service│  │Payment Svc   │
   │      :8001     │  │    :8002     │  │    :8003     │  │    :8004     │
   └────────────────┘  └──────────────┘  └──────────────┘  └──────────────┘
              ┌────────────────┐         ┌────────────────┐
              ▼                ▼         ▼                ▼
   ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
   │Logistics Svc │  │AfterSale Svc │  │    MySQL     │  │ Redis/RabbitMQ│
   │    :8005     │  │    :8006     │  │    :3306     │  │ 6379 / 5672   │
   └──────────────┘  └──────────────┘  └──────────────┘  └──────────────┘
```

- 外部客户端只访问 Gateway（:8000）；服务间经 `ecommerce-net` 桥接网络以服务名互访（禁止 localhost）。
- 内部接口 `/api/v1/internal/**` 由 Gateway 拦截（404），不对外暴露。
- 架构图：`docs/architecture.mmd`（Mermaid）。

## 4. 服务说明

| 服务 | 端口 | 职责 |
|---|---|---|
| gateway | 8000 | 统一请求 ID、异常处理、认证透传、按路径前缀反向代理 |
| product-service | 8001 | 商品域：SPU/SKU/分类建档、上架/下架 |
| inventory-service | 8002 | 库存域：预占/释放/确认（原子扣减防超卖）、流水、事件回补 |
| order-service | 8003 | 订单域：下单、7 状态状态机、取消/发货/确认、超时任务、事件消费 |
| payment-service | 8004 | 支付域：发起支付、HMAC 回调验签、幂等、退款 |
| logistics-service | 8005 | 物流域：物流单创建/查询/同步 |
| after-sale-service | 8006 | 售后域：仅退款/退货退款、审核、退货签收、退款重试 |

## 5. 本地启动

```bash
# 1. 创建虚拟环境并安装（shared + 全部服务）
python -m venv .venv
source .venv/Scripts/activate        # Windows；Linux/macOS: source .venv/bin/activate
make install-dev                     # 无 make 时: pip install -e ./shared && pip install -e "./services/xxx[dev]"

# 2. 启动单个服务（需先有 MySQL/Redis/RabbitMQ；推荐直接走 Docker，见第 7 节）
cd services/gateway && uvicorn app.main:app --host 127.0.0.1 --port 8000

# 3. 或一键后台启动全部服务（日志在 logs/）
make run-all
curl http://127.0.0.1:8000/health
```

## 6. 数据库初始化

首次启动自动完成（幂等，可重复执行）：

1. **建库**：`database/init/01-create-databases.sql`（MySQL 容器首次初始化创建 7 个业务库）；
2. **迁移**：一次性 `migrate` 服务对 7 个 schema 执行 `alembic upgrade head`；
3. **种子数据**：`deploy/migrate/seed.py` 执行 `database/init/02-seed-data.sql`（167 SPU、3 用户、角色权限 34 项装配）。

手动执行：`make db-seed` / `make db-migrate`（详见 `deploy/README.md`）。

## 7. Docker 启动

```bash
cp .env.example .env        # 可选：默认值可直接启动；生产必须改密钥
docker compose up -d        # 首次构建镜像并启动全部 10 个容器
docker compose ps           # 预期全部 Up (healthy)，migrate 为 Exited (0)
```

- 数据持久化：`mysql-data` / `redis-data` / `rabbitmq-data` 命名卷（`docker compose down` 不删数据；`down -v` 才清空）。
- 停止：`docker compose down`。
- 完整部署/排障文档：`docs/部署-deployment.md`。

## 8. Swagger 地址

- Gateway 聚合入口：`http://localhost:8000/docs`（/openapi.json）
- 各服务直连（容器内部/测试）：`http://localhost:8001/docs` ~ `http://localhost:8006/docs`
- API 说明（权限矩阵）：`docs/API文档-api.md`

## 9. 测试命令

```bash
# 业务验收 F01-F10（conftest 自动启动 7 服务子进程，连接 Docker 中的 MySQL/Redis/RabbitMQ）
# 运行前需停掉业务容器避免端口冲突：docker compose down（保留数据卷）
pytest tests/acceptance/ -v

# 安全测试（手机号脱敏：单元 + API 级，复用 acceptance 环境）
pytest tests/security/ -v

# 服务健康 / 数据库集成 / 事件一致性（C-8 e2e）
pytest tests/test_services_health.py tests/test_database_integration.py tests/test_event_consistency.py -v

# 性能测试（耗时较长，需 Docker 基础设施）
pytest tests/performance/ -v
```

## 10. F01-F10 验收结果

**FINAL ACCEPTANCE: PASS** — F01-F10 全部 10/10 验收项通过（27/27 用例，2026-08-25 全量运行）。

| 编号 | 验收项 | 结果 | 关键验证 |
|---|---|---|---|
| F01 | 创建订单 | ✅ PASS | 归属/金额/库存扣减；伪造 buyer_id 无效；MERCHANT 下单 403 |
| F02 | 库存不足 | ✅ PASS | 超量 40910、库存分毫不动 |
| F03 | 并发不超卖 | ✅ PASS | 100 并发抢 10 件：成功 10、无超卖 |
| F04 | 取消释放库存 | ✅ PASS | 释放预占；重复取消幂等；他人订单 403/404 |
| F05 | 支付回调幂等 | ✅ PASS | 回调 3 次仅处理 1 次；BUYER/MERCHANT 调回调 403 |
| F06 | 订单发货 | ✅ PASS | SHIPPED + 物流单；sold 落账；跨商户 403/404 |
| F07 | 确认收货 | ✅ PASS | COMPLETED + 完成时间；重复确认幂等 |
| F08 | 超时自动取消 | ✅ PASS | CANCELLED + 库存回补；仅 SYSTEM 可调 |
| F09 | 售后退款 | ✅ PASS | 仅退款/退货退款；退款/回补不重复；越权 403/404 |
| F10 | 订单查询 | ✅ PASS | 分页/筛选/详情；BUYER/MERCHANT 数据隔离 |

**验收结论与其它状态（如实说明）**：
- 测试全量：acceptance 27/27 + health 8/8 + DB 集成 12/12 + 事件一致性 4/4 + **安全（手机号脱敏）9/9 = 60/60 PASS**（Windows 开发环境，2026-08-25）。
- **DEPLOYMENT ACCEPTANCE: NOT READY**（Linux 正式部署验收未执行）。
- **PERFORMANCE ACCEPTANCE: NOT READY**（订单创建 P99 实测 4~60s，目标 <500ms；详见 `docs/性能报告-performance-report.md`）。
- 安全验收 AUTH01-AUTH10 + **PHONE-MASKING**（手机号脱敏）全部有实际覆盖并通过：`docs/安全验收报告-security-acceptance-report.md`。
- 交付物审计与风险项：`docs/最终交付清单-final-delivery-checklist.md`；差异记录：`docs/假设差异-assumptions.md`。

## 文档索引

| 文档 | 内容 |
|---|---|
| [docs/架构-architecture.md](docs/架构-architecture.md) | 系统架构 |
| [docs/数据库-database.md](docs/数据库-database.md) / [docs/ER图-er-diagram.md](docs/ER图-er-diagram.md) | 数据库设计与 ER 图 |
| [docs/订单流程-order-flow.md](docs/订单流程-order-flow.md) / [docs/库存流程-inventory-flow.md](docs/库存流程-inventory-flow.md) / [docs/支付流程-payment-flow.md](docs/支付流程-payment-flow.md) / [docs/物流流程-logistics-flow.md](docs/物流流程-logistics-flow.md) / [docs/售后流程-after-sale-flow.md](docs/售后流程-after-sale-flow.md) | 核心流程 |
| [docs/一致性-consistency.md](docs/一致性-consistency.md) | 最终一致性（Outbox/MQ/DLQ/幂等） |
| [docs/权限模型-permission-model.md](docs/权限模型-permission-model.md) / [docs/角色模型-role-model.md](docs/角色模型-role-model.md) / [docs/数据隔离-data-isolation.md](docs/数据隔离-data-isolation.md) / [docs/角色API矩阵-role-api-matrix.md](docs/角色API矩阵-role-api-matrix.md) | 角色权限与数据隔离 |
| [docs/API文档-api.md](docs/API文档-api.md) | API 文档（与实际 OpenAPI 一致） |
| [docs/部署-deployment.md](docs/部署-deployment.md) | 部署文档 |
| [docs/测试-testing.md](docs/测试-testing.md) | 测试文档 |
| [docs/性能报告-performance-report.md](docs/性能报告-performance-report.md) | 性能报告 |
| [docs/验收报告-acceptance-report.md](docs/验收报告-acceptance-report.md) | 业务验收报告 |
| [docs/安全验收报告-security-acceptance-report.md](docs/安全验收报告-security-acceptance-report.md) | 安全验收报告（AUTH01-AUTH10） |
| [docs/假设差异-assumptions.md](docs/假设差异-assumptions.md) | 假设与差异记录 |
| [docs/最终交付清单-final-delivery-checklist.md](docs/最终交付清单-final-delivery-checklist.md) | 最终交付清单与审计结论 |

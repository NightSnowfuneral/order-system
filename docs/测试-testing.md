# 测试文档（Testing）

> 阶段18 审计：本文档完全基于当前实际存在的测试代码（tests/ 目录）与最近一次实际运行结果，未包含任何不存在或未执行的测试。

## 1. 测试总览

| 目录/文件 | 类型 | 内容 | 运行方式 |
|---|---|---|---|
| `tests/acceptance/`（10 个 test_f0x.py + conftest.py） | 业务验收（F01-F10） | 27 个用例，真实 7 服务 + 真实 MySQL/Redis/RabbitMQ | `pytest tests/acceptance/ -v` |
| `tests/performance/`（3 个 pytest + 4 个诊断 + 1 种子脚本） | 性能测试 | 订单创建并发/防超卖/百万查询 + 链路诊断 | `pytest tests/performance/` |
| `tests/test_services_health.py` | 服务健康 | 7 服务启动 + /health 结构（8 用例） | `pytest tests/test_services_health.py -v` |
| `tests/test_database_integration.py` | 数据库集成 | schema/迁移/约束/索引/seed（12 用例） | `pytest tests/test_database_integration.py -v` |
| `tests/test_event_consistency.py` | 事件一致性（C-8 e2e） | 六事件全链路/幂等/重试 DLQ/Outbox 补发（4 用例） | `pytest tests/test_event_consistency.py -v` |
| `tests/security/`（2026-08-25 新增） | 安全测试（手机号脱敏） | mask_phone 单元 6 用例 + API 级（创建/列表/详情脱敏、DB 保持真实值、OpenAPI 无完整号码、日志静态检查）9 用例 | `pytest tests/security/ -v` |

**分类说明（按实际存在）：**
- **Acceptance Test**：tests/acceptance/（27 用例）
- **Performance Test**：tests/performance/（含并发、防超卖、百万数据查询、诊断脚本）
- **Integration Test**：tests/test_database_integration.py、tests/test_event_consistency.py（真实 DB/MQ 集成）
- **Health Test**：tests/test_services_health.py
- **Unit Test**：当前 tests/ 目录中**未发现**独立单元测试文件（shared/ 包内含 tests/，不属于本项目验收范围，未统计）

## 2. 运行环境与 Fixture（tests/acceptance/conftest.py）

- **服务启动**：`services` fixture（session 级）以 subprocess 启动 7 个 uvicorn 子进程（127.0.0.1:8000-8006，cwd=services/<dir>），注入 `APP_NAME`/`LOG_LEVEL=WARNING`/`DB_URL`（`mysql+pymysql://root:root123@127.0.0.1:3307/{db}`）/`JWT_SECRET`；60s 内轮询 /health 就绪；日志写入 `logs/acceptance-{name}.log`。
- **身份**：`_token`/`_auth` 使用与生产一致的 `shared.auth.create_token` 真实签名（JWT_SECRET=`ecommerce-order-jwt-secret-0123456789abcdef`）；角色权限按 seed 装配：`BUYER_PERMS`（11 项）/`MERCHANT_PERMS`（9 项）/`SYSTEM_PERMS`（15 项）。
- **身份 fixture**：`buyer_a`（seed buyer001, uid=1）、`buyer_b`（uid=2）、`merchant_a`（uid=1001, merchant_id=1001）、`merchant_b`（uid=2001, merchant_id=2001）、`sys_h`（uid=999, SYSTEM）。
- **基础设施连接**：MySQL `127.0.0.1:3307`（root/root123，pymysql autocommit=True 避免 REPEATABLE READ 快照问题）；Redis/RabbitMQ 经服务默认配置连接（`127.0.0.1`）。
- **辅助函数**：`db`/`q`/`wait_until`/`stock`/`order_status`/`wait_order_status`/`count`、`new_sku`（真实 API 建档+上架+库存初始化+adjust）、`adjust_stock`、`create_order`、`pay_and_callback`、`callback`（HMAC 签名）、`ship_order`（503 有界重试）、`concurrent_create_orders`（多线程并发下单）、`sign_cb`（回调签名）。

## 3. F01-F10 验收测试（tests/acceptance/）

| 文件 | 用例 | 验证内容 |
|---|---|---|
| test_f01.py | 3 用例 | 创建订单成功（归属/金额/库存扣减/PENDING_PAYMENT）；请求体伪造 buyer_id 被忽略；MERCHANT 下单 403 |
| test_f02.py | 2 用例 | 库存不足拒绝（40910）且库存不动；恰好买完后超量再失败（不永久锁定） |
| test_f03.py | 1 用例 | 100 买家并发抢 10 库存不超卖（success≤10、available≥0、OCCUPY 流水=成功数） |
| test_f04.py | 3 用例 | 取消待支付订单库存回补；重复取消幂等；他人订单不可取消；已支付订单不可按待支付取消 |
| test_f05.py | 3 用例 | 回调成功 PENDING_PAYMENT→PENDING_SHIPMENT；同 callback_id 重复回调仅处理一次；不同 callback_id 幂等；BUYER/MERCHANT 调回调 403 |
| test_f06.py | 3 用例 | 商家发货 SHIPPED + 物流单 + 库存 sold 落账；MERCHANT_A 不能发 B 订单；BUYER 发货 403 |
| test_f07.py | 3 用例 | 确认收货 COMPLETED + 完成时间；重复确认幂等；他人订单不可确认；MERCHANT 确认 403 |
| test_f08.py | 3 用例 | 超时取消（expire_at 回拨模拟）+ 库存回补；批量任务幂等；BUYER/MERCHANT 调 SYSTEM 接口 403 |
| test_f09.py | 4 用例 | 仅退款全流程（申请→审核→退款→CLOSED，退款记录唯一）；退货退款全流程（库存 sold→available 回补）；BUYER_B 不能操作 A 售后；MERCHANT_A 不能审核 B 售后 |
| test_f10.py | 2 用例 | 订单列表分页/状态筛选/详情；数据隔离（BUYER 只见自己、MERCHANT 只见本商户、跨身份 403/404） |

## 4. 服务健康与数据库集成测试

- **test_services_health.py**（8 用例）：7 服务子进程启动 + /health 返回结构（status/version/uptime 等字段断言）。
- **test_database_integration.py**（12 用例）：7 schema 与表存在；Alembic 版本已应用；金额字段为 DECIMAL 无 FLOAT；UTC 时间戳非空；核心查询索引存在；业务编号唯一；外键约束生效（order_items 需存在订单、user_roles 需存在用户）；预留记录防重复释放；seed 数据加载与抽查。
- **test_event_consistency.py**（4 用例，C-8 最终一致性 e2e，pika 直连 RabbitMQ）：六事件全链路（OrderCreated→…→RefundCompleted 六事件顺序消费）；重复消息幂等；处理失败重试后进 DLQ；Outbox 失败行由 relay 补发。

## 5. 性能测试（tests/performance/，已有结果，本阶段未重新执行）

| 文件 | 场景 |
|---|---|
| test_order_performance.py | `test_order_create_perf[c10/c50/c100/c500]`：订单创建并发（10×50 / 50×20 / 100×20 / 500×10 请求），断言 fail=0 且 P99<500ms |
| test_order_concurrency.py | `test_f03_concurrency_no_oversell`：并发防超卖 + 无幽灵预留（净预占=订单数、ghost=0） |
| test_order_query_performance.py | 百万订单分页/筛选/详情/商家视图 + 数据隔离（SOPERF<100 万则 skip） |
| diag_chain.py / diag_c_only.py / diag_conn.py / diag_c1.py / diag_c5.py | 链路耗时诊断（get_sku/occupy/全链路）、连接复用对比、单连接/5 并发诊断，结果写 logs/diag-*.json |
| seed_million_orders.py | 非 pytest 脚本：递归 CTE 批插 100 万条 SOPERF 订单 |

**最近一次实际结果**（logs/perf-final-*.log，2026-08-24）：C10 P99=4012ms、C50=16697ms、C100=29265ms、C500=60376ms（目标 <500ms，全部 FAIL）；百万查询 2/2 PASS。结论见 [docs/性能报告-performance-report.md](性能报告-performance-report.md)：**PERFORMANCE ACCEPTANCE: NOT READY**。

## 6. 最近一次验收运行结果（Windows 开发环境，2026-08-25）

| 测试组 | 结果 |
|---|---|
| tests/acceptance/（F01-F10） | **27/27 PASS**（本次 74.3s；历史全量约 97s） |
| tests/test_services_health.py | **8/8 PASS** |
| tests/test_database_integration.py | **12/12 PASS** |
| tests/test_event_consistency.py | **4/4 PASS** |
| tests/security/（手机号脱敏，本次新增） | **9/9 PASS**（单元 6 + API 级 3） |

> 说明：以上为 Windows + Docker Desktop（MySQL/Redis/RabbitMQ 容器化）环境实际执行结果；Linux 正式部署验收未执行（见 [部署-deployment.md](部署-deployment.md) 第 16 节）。脱敏回归：手机号脱敏实现后 F01-F10 全量重跑 27/27 不受影响（2026-08-25）。

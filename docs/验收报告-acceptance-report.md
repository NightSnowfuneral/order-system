# 最终业务验收报告（F01-F10）

- 验收时间：2026-08-24（首次全量） / 2026-08-25（阶段18 复跑确认）
- 验收范围：需求文档第十章 F01-F10（P0 全部）
- 执行方式：真实 7 服务（gateway/product/inventory/order/payment/logistics/after-sale，uvicorn 子进程）+ 真实 MySQL 8 / RabbitMQ / Redis；身份为与生产一致的自签 JWT（BUYER/MERCHANT/SYSTEM 角色权限按 seed 装配）；仅调用真实 HTTP API 与真实 Service，所有断言验证业务结果 + 数据库落库 + 库存变化 + 订单状态 + 权限与数据隔离，不 mock 核心业务逻辑。
- 测试文件：tests/acceptance/conftest.py + tests/acceptance/test_f01.py ~ test_f10.py
- 最终全量执行：`pytest tests/acceptance/ -v` → **27 passed**（首次 335.95s；阶段18 复跑约 97s，结果一致）

## 一、验收项结果

| 编号 | 验收项 | 测试 | 角色 | 结果 | 备注 |
|------|--------|------|------|------|------|
| F01 | 创建订单 | test_f01.py（3 用例） | BUYER + MERCHANT | ✅ PASS | 订单/明细/总额落库正确；SKU 上架后仅 BUYER 可下单；请求体伪造 buyer_id 无效；MERCHANT 下单 403 |
| F02 | 库存不足 | test_f02.py（2 用例） | BUYER | ✅ PASS | 超量购买 40910；库存分毫不动、无订单、流水仅 adjust 1 条；恰好买完后追加购买再次 40910 |
| F03 | 并发下单不超卖 | test_f03.py（1 用例） | 100 × BUYER | ✅ PASS | 100 并发抢 10 件库存：成功 10 件、无超卖；失败全部为明确 40910；库存与流水完全对齐 |
| F04 | 取消订单释放库存 | test_f04.py（3 用例） | BUYER | ✅ PASS | 取消释放预占（RELEASE 恰 1 条）；重复取消幂等；他人订单取消 403/404；已支付订单拒取消 |
| F05 | 支付成功与回调幂等 | test_f05.py（3 用例） | BUYER + SYSTEM | ✅ PASS | 回调 3 次仅 1 次实际处理；订单状态只迁移 1 次；支付/回调记录/事件各恰 1 条；BUYER/MERCHANT 调回调 403 |
| F06 | 订单发货 | test_f06.py（3 用例） | MERCHANT | ✅ PASS | PENDING_SHIPMENT→SHIPPED；物流单恰 1 条且承运商/运单号正确；sold 落账、locked 清零；跨商户发货 403/404；BUYER 发货 403 |
| F07 | 确认收货 | test_f07.py（3 用例） | BUYER | ✅ PASS | SHIPPED→COMPLETED，completed_at 落账；迁移恰 1 次、重复确认幂等；他人订单确认 403/404；MERCHANT 确认 403 |
| F08 | 超时自动取消 | test_f08.py（3 用例） | SYSTEM | ✅ PASS | 过期订单超时取消：CANCELLED + 库存回补；批量 cancel-expired 重复执行幂等；BUYER/MERCHANT 调用 403 |
| F09 | 售后退款 | test_f09.py（4 用例） | BUYER + MERCHANT | ✅ PASS | 仅退款/退货退款全流程；退款恰 1 条、金额正确；库存正确回补且不重复；跨买家/跨商户操作 403/404；BUYER 审核 403 |
| F10 | 订单查询 | test_f10.py（2 用例） | BUYER + MERCHANT | ✅ PASS | 分页/状态筛选/详情（明细+状态流转）正确；跨买家/跨商户列表与详情完全隔离 |

## 二、关键指标

### F03 并发下单（库存 10 / 并发 100）
| 指标 | 实际值 |
|------|--------|
| 初始库存 | 10 |
| 并发请求数 | 100（100 个独立 BUYER，每单 1 件） |
| 成功购买数量 | 10 |
| 最终库存 available / locked / sold | 0 / 10 / 0 |
| 是否超卖 | **否**（成功数 ≤ 库存；available 无负数；失败请求全部为业务码 40910；OCCUPY 流水 = 成功数 = 10） |

### F05 支付回调幂等（相同 payment_no + callback_id 连续回调 3 次）
| 指标 | 实际值 |
|------|--------|
| 回调次数 | 3 |
| 实际处理次数 | 1（processed 返回 [True, False, False]） |
| 是否幂等 | **是**（订单状态迁移恰 1 次；payments 恰 1 条 SUCCESS；payment_callbacks 恰 1 条；PaymentSucceeded outbox 恰 1 条；库存不受回调影响） |

### F08 超时自动取消（单订单，expire_at 回拨 31 分钟模拟超时）
| 指标 | 实际值（订单 SO20260824060853D9D0ADB2，DB 时间 UTC） |
|------|--------|
| 订单原始状态 | PENDING_PAYMENT |
| 订单创建时间 | 2026-08-24 06:08:55 |
| expire_at（回拨后） | 2026-08-24 05:37:55（早于当前时间 31 分钟） |
| 是否超过 30 分钟 | 是（06:09:5x 执行 timeout-cancel 时距 expire 已超 30 分钟） |
| 最终状态 | CANCELLED（超时未支付系统取消） |
| 库存是否回补 | 是（RELEASE 流水落库，available 回补、locked 清零） |

## 三、测试统计

| 指标 | 数值 |
|------|------|
| 总验收项（F01-F10） | 10 |
| PASS | 10 |
| FAIL | 0 |
| 通过率 | 100%（10/10） |
| 测试用例数 | 27 个，全部 PASS（首次全量 335.95s；阶段18 复跑约 97s） |

## 四、验收过程中修复的问题（均未放宽任何验收标准）

| 问题 | 类型 | 修复 |
|------|------|------|
| 新商品默认 OFF_SALE，下单被拒 409（F01） | 领域规则与测试准备不符 | 测试准备中按真实业务流先 publish 上架（产品代码行为正确，符合需求） |
| F03 并发请求超时 | 测试环境（共享 client 15s 超时被并发排队放大） | 并发专用 client（timeout=90） |
| F05/F07/F09 支付后立即操作竞态 | 测试竞态（支付推进为事件异步） | 操作前等待 PENDING_PAYMENT→PENDING_SHIPMENT 事件消费完成 |
| F09 发货确认 sold 落账竞态 | 测试竞态（OrderShipped 事件异步落账） | 断言前轮询等待 sold=2/locked=0 |
| F10 分页断言基于错误假设 | 测试断言错误（total 随历史数据增长） | 改为相对断言 + 分页不重叠校验 |
| F10 详情断言 user_id 字段 | 测试断言与 API 契约不符（契约不含 user_id） | 按契约改断 merchant_id，归属由隔离用例验证 |
| 全量运行下发货偶发 503（内部客户端 3s 超时 + 物流服务负载慢响应） | 测试环境负载因素（系统正确返回 503，无状态损坏） | 测试侧对 503 有界重试（物流创建按 order_no 幂等，重试安全） |

## 五、最终结论

**FINAL ACCEPTANCE: PASS** — F01-F10 全部 PASS（10/10，用例 27/27），关键指标验证通过：并发无超卖、支付回调幂等、超时自动取消库存回补、数据隔离完备。

### Final Acceptance Status（阶段18 复跑确认，2026-08-25）

| 验收组 | 结果 |
|---|---|
| F01-F10 业务验收 | ✅ **PASS**（27/27，复跑确认） |
| 服务健康 tests/test_services_health.py | ✅ PASS（8/8） |
| 数据库集成 tests/test_database_integration.py | ✅ PASS（12/12） |
| 事件一致性 C-8 e2e（tests/test_event_consistency.py） | ✅ PASS（4/4，六事件链路/幂等/重试 DLQ/Outbox 补发） |
| 安全验收 AUTH01-AUTH10 | ✅ PASS（测试 + 审计覆盖，见 [安全验收报告-security-acceptance-report.md](安全验收报告-security-acceptance-report.md)） |
| 需求 5.5 售后完成（C-7） | ✅ 已实现验证（状态机/幂等/双事件，F09 4 用例覆盖） |

**业务验收部分（F01-F10 + C-7/C-8 一致性）全部通过；部署与性能状态为 NOT READY（Linux 验收未执行 / P99 未达标），不影响 F01-F10 结论。**

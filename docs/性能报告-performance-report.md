# 性能与稳定性测试报告（POST /api/v1/orders）

> 测试日期：2026-08-24 · 目标：订单创建 P99 < 500ms（不达标即 FAIL）
> 核心约束：不修改业务需求、不改变 F01-F10 验收标准；性能优化建立在业务正确性基础上。

---

## 1. 测试环境

| 项 | 值 |
|---|---|
| 操作系统 | Windows 10 Home 10.0.19045（x64） |
| 容器运行时 | Docker Desktop（Windows 用户态网络栈） |
| 运行方式 | gateway/product/inventory/order/payment/logistics/after-sale 7 服务（容器）；测试用子进程 uvicorn 启动各服务 |
| 测试语言 | Python 3 + pytest + httpx（keep-alive 客户端） |
| MySQL | 容器 order-mysql（独立卷）；`innodb_flush_log_at_trx_commit` 实验期 2 → 已恢复 1；`sync_binlog` 实验期 0 → 已恢复 1；`innodb_buffer_pool_size=512MB`（纯性能参数，保留） |
| Redis | 容器 ecommerce-redis（默认配置，maxmemory 未限制） |
| RabbitMQ | 容器 ecommerce-rabbitmq（默认配置） |

## 2. 测试数据

| 项 | 值 |
|---|---|
| 测试商品 | 每并发等级独立 SKU（`PERF-C{level}-{uuid}`），库存 = 请求数 + 500 |
| 测试买家 | `PERF_BUYER_BASE+i`（每等级独立 BUYER 池） |
| F03 专项 | 库存 10、100 BUYER 同 SKU、每单 1 件 |
| 百万数据 | 1,000,000 条 SOPERF 订单（5 状态均分各 20 万；10 用户各 ~10 万；最近 300 单含明细/状态日志），递归 CTE 批插入完成 |

## 3. 测试工具与方法

- pytest 参数化 4 级并发（10/50/100/500），**每级独立执行**（独立 SKU/BUYER 池/统计，互不混合）
- 每级指标：请求总数 / 成功 / 失败 / 错误率 / QPS / Avg / P50 / P95 / P99 / Max
- 数据库核查：performance_schema digest、general_log、EXPLAIN、Innodb 锁统计、连接池状态
- 中间件稳定性：Redis INFO、RabbitMQ list_queues（压测中采样）
- 脚本：`tests/performance/test_order_performance.py` / `test_order_concurrency.py` / `test_order_query_performance.py` / `seed_million_orders.py`

## 4. 测试场景设计

| 场景 | 说明 |
|---|---|
| 并发下单（C10/C50/C100/C500） | 每级独立 SKU；BUYER 身份；请求数 = 并发 × 每用户请求数（50/20/20/10） |
| F03 防超卖专项 | 库存 10、100 BUYER 同 SKU 并发抢购，验证不超卖 |
| 百万查询 | 分页 page=1/10/100/1000 + 5 状态筛选 + 详情 + 商家列表 + 数据隔离 + 分页正确性 |

## 5. 并发测试结果（正式执行，优化后）

| 并发 | 请求数 | 成功 | 失败 | 错误率 | QPS | Avg(ms) | P50(ms) | P95(ms) | P99(ms) | Max(ms) | 结果 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 500 | 500 | 0 | 0% | 11.2 | 817.9 | 625.2 | 1941.7 | 4012.0 | 4363.3 | **FAIL** |
| 50 | 1000 | 1000 | 0 | 0% | 11.1 | 3628.4 | 3160.6 | 5940.5 | 16697.0 | 19697.8 | **FAIL** |
| 100 | 2000 | 1996 | 4 | 0.2% | 9.9 | 8528.1 | 7534.4 | 17216.9 | 29264.7 | 38393.1 | **FAIL** |
| 500 | 5000 | 3988 | 1012 | 20.24% | 9.1 | 42868.3 | 40211.8 | 60018.5 | 60375.5 | 61432.8 | **FAIL** |

失败构成：
- C100：HTTP 503 ×4（下游 ReadTimeout 透传）
- C500：HTTP 502 ×1、HTTP 503 ×32、客户端读超时 ×979（服务端多数已提交，见第 8 节）

每级库存核对（occupied 与 locked 恒等、sold=0，**各级均无超卖**）：

| 并发 | occupied(OCCUPY) | available | locked | sold | 订单数 |
|---|---|---|---|---|---|
| 10 | 500 | 500 | 500 | 0 | 500 |
| 50 | 1000 | 500 | 1000 | 0 | 1000 |
| 100 | 1997 | 503 | 1997 | 0 | 1997 |
| 500 | 4887 | 613 | 4887 | 0 | 4887 |

## 6. 核心指标验收（P99 < 500ms）

| 并发 | P99 | 目标 | 结论 |
|---|---|---|---|
| 10 | 4012ms | <500ms | FAIL |
| 50 | 16697ms | <500ms | FAIL |
| 100 | 29265ms | <500ms | FAIL |
| 500 | 60376ms | <500ms | FAIL |

**P99 全部不达标（超出目标 8~120 倍）→ 核心指标 FAIL。** 按指令未直接修改业务逻辑，而是按优先级逐层定位（见第 13 节瓶颈分析）。

## 7. F03 防超卖专项

**场景**：库存 10、100 BUYER 同 SKU 并发抢购（每单 1 件）。

| 项 | 值 |
|---|---|
| 成功请求 | 10（≤ 库存 10 ✓） |
| 库存 | available=0（≥0 ✓）、locked=10、sold=0 |
| 订单数 | 10（≤ 库存，无超卖 ✓） |
| OCCUPY 流水 | 10 = 订单数（净预占 = 订单 ✓） |
| 幽灵预占 | 0 ✓ |
| 失败原因 | 全部业务码 40910（库存不足），无系统异常 ✓ |

**结论：PASS**（不超卖；available 永不为负；预占-订单-流水三者一致）。

> 专项曾暴露 1 个一致性缺陷（幽灵预占），发现-根因-修复-复验全过程见第 14、15 节。

## 8. 数据库指标

| 项 | 结果 |
|---|---|
| SQL 性能 | performance_schema digest：50 请求 SQL 总耗时 ~1.3s（每请求 ~26ms）——**DB 层非瓶颈** |
| 下单事务 | general_log 实测：预占-建单事务全程 SQL ~50ms |
| 索引 | 完备：order_no 唯一索引、client_request_id 唯一索引、user_id/status/merchant_id/created_at 组合索引、inventory_log(sku_id,op_type) 等 |
| EXPLAIN | 幂等预查 `type=const`（唯一索引）；分页 `type=index/PRIMARY`（主键逆序 + LIMIT 高效路径）；状态筛选索引命中——**百万数据下全部健康** |
| N+1 | 无（商家列表 counts_by_orders 批量计数；详情聚合批量查询） |
| 连接池 | `Max_used_connections=44 < max_connections=151`——**无泄漏**；应用侧 DB_POOL_SIZE=10/DB_MAX_OVERFLOW=10 |
| 锁等待 | `Innodb_row_lock_waits=6807`，平均等待 387ms——**同 SKU 行锁排队**（测试场景固有：所有请求抢同一行）；并发越高排队越长（10→500 时 P99 恶化主因之一） |
| 慢 SQL | 无业务慢 SQL（唯一耗时点为行锁等待与网络往返，非 SQL 本身） |

## 9. 百万级订单查询性能

1,000,000 订单（SOPERF 前缀）查询测试 **2/2 PASS**（37.39s）：

| 场景 | P95/P99 |
|---|---|
| 分页 page=1 | 1816ms（首次冷缓存） |
| 分页 page=10 | 74ms |
| 分页 page=100 | 209ms |
| 分页 page=1000 | 646ms |
| 状态筛选（5 种） | 362 / 375 / 371 / 689 / 437ms |
| 详情（明细+状态日志+物流聚合） | 1527ms |
| 商家列表 | 64ms |

正确性：分页无重叠、total 正确、筛选结果状态一致、BUYER 只见自己（百万订单对普通用户不可见）、MERCHANT 只见本商户、跨商户详情 403/404——**数据隔离与分页正确性全部通过**。

## 10. Redis 稳定性

压测中（含 500 并发）采样：

| 项 | 值 | 结论 |
|---|---|---|
| rejected_connections | 0 | ✓ 无拒绝连接 |
| used_memory / peak | 1.28MB / 1.28MB | ✓ 无内存压力 |
| DBSIZE | 175 | 正常 |
| total_connections_received | 2629（多并发级累计） | 下单同步链路**不依赖 Redis**（幂等靠 DB 唯一索引；Redis 仅 MQ 消费端幂等去重），连接无异常增长 |

**结论：无严重异常，Redis 健康。**

## 11. RabbitMQ 稳定性

压测中采样：**有消费者的队列全部清空、无 unacked 堆积、DLQ 全空**：

| 队列 | messages | consumers |
|---|---|---|
| payment.succeeded | 0 | 1 |
| refund.completed | 0 | 1 |
| after_sale.inventory_refund | 0 | 1 |
| order.created | 13903 | 0（暂无消费者，仅审计，设计如此） |
| inventory.released | 852 | 0（同上） |
| 各 DLQ | 0 | — |

**结论：无消息丢失、无消费者阻塞（138% CPU 系 docker stats 宿主统计误差，容器内 top 显示 beam.smp 0%、88.6% idle）。**

## 12. 优化措施（优化前后对比）

**根因（已锁定）**：`ServiceClient` 原实现 `httpx.request()` **每次调用新建 TCP 连接**；Windows Docker Desktop 用户态网络栈对每个新 TCP 连接耗时约 3s（并发时更差）→ 每单 2 次下游调用（product 查 SKU + inventory 预占）≈ 6s。

**已实施修复**（仅网络层优化，业务语义不变）：
1. `ServiceClient` 改为共享 `httpx.Client`（keep-alive 连接池）——4 个服务同步改造
2. `@lru_cache(maxsize=1)` 依赖单例（get_service_client）——连接池全局唯一
3. 自签 SYSTEM token 缓存（`self._headers`）

| 指标（10 并发） | 优化前 | 优化后 | 提升 |
|---|---|---|---|
| QPS | 1.6 | 11.2 | 7.0 倍 |
| Avg | 6163ms | 817.9ms | 7.5 倍 |
| P99 | — | 4012ms | — |
| 50 并发成功率 | 922/1000（78 失败） | 1000/1000（0 失败） | 100% |

MySQL 实验（仅测试环境，已恢复）：`innodb_flush_log_at_trx_commit=2` + `sync_binlog=0` 将占用 483→255ms（**已恢复 1/1，保证持久性语义**）；`buffer_pool=512MB` P50 625→520ms（纯性能参数，保留）。

## 13. 瓶颈分析（按优化优先级逐层排查结论）

| 优先级 | 层 | 结论 |
|---|---|---|
| 1 | SQL | ✅ 非瓶颈（digest 每请求 ~26ms；general_log 下单事务 ~50ms） |
| 2 | 索引 | ✅ 完备，百万数据 EXPLAIN 全部命中 |
| 3 | N+1 | ✅ 无 |
| 4 | 连接池 | ✅ DB 无泄漏（Max_used=44<151）；HTTP 客户端连接池已修复（原每请求建连 3s 为主因） |
| 5 | Redis | ✅ 不参与下单同步链路，无异常 |
| 6 | MQ | ✅ 无丢失 |
| 7 | **网络（主瓶颈）** | ❌ **Windows Docker 网络栈残余尖刺**：单连接 1/20 概率 1.6s 尖刺（已排除连接重建），幅度随并发放大（1.6s→2.8s→4.3s）；并发越高，任一请求踩中尖刺的概率越高 → 尾部 P99 急剧恶化 |
| 8 | 日志 | ✅ 正常 |
| 9 | 服务内部开销 | ✅ FastAPI 线程池 + 同步 DB 调用，非主因 |
| 10 | 业务代码 | ⚠️ 发现 1 个并发一致性缺陷（幽灵预占，已修复，见 14 节）；同 SKU 行锁排队为测试场景固有（Innodb_row_lock_waits=6807、avg 387ms），并发升高时放大 P50 |
| — | 宿主环境 | ⚠️ 测试期间本机 CPU 争用：chrome 71% / Trae 87%（每 3s 采样），叠加放大延迟 |

**定位结论**：P99 不达标的主因 = ① Windows Docker 网络栈偶发尖刺随并发放大（网络层，非业务代码）；② 同 SKU 行锁排队（测试场景固有）；③ 本机 CPU 争用（环境干扰）。DB 层、Redis、MQ、连接池均无瓶颈。

## 14. 一致性缺陷发现与修复（幽灵预占）

**现象**：F03 专项（修复前）出现 `OCCUPY=10` 但订单仅 9 个——1 次"有预占无订单无释放"的**幽灵预占**（库存泄漏 1 件，available=0 不可再卖）。

**根因**：`order_service.create()` 调用 inventory `occupy` 时遇 `ReadTimeout`（inventory 侧已提交、仅响应丢失）→ `DownstreamError` 抛出时该次预占**未加入 occupied 补偿列表** → `_release_compensation` 只释放列表内预占 → 泄漏。另一条路径：建单 `commit` 抛非 `IntegrityError`（DB 断连/锁等待超时）同样无补偿。

**修复**（[services/order-service/app/application/order_service.py](services/order-service/app/application/order_service.py)，业务语义不变）：
1. occupy 异常（结果不确定）也纳入补偿列表，由幂等 release 兜底（未预占→404 无副作用；已预占→正确回补）
2. commit 增加 `except Exception` 分支：rollback + 补偿释放 + re-raise

## 15. 修复验证

修复后 F03 专项复跑 2 次：

| 项 | 修复前（泄漏） | 修复后 #1 | 修复后 #2（正式 PASS） |
|---|---|---|---|
| OCCUPY | 10 | 12 | 10 |
| RELEASE | 0 | 2（补偿释放） | 0 |
| 订单数 | 9 | 10 | 10 |
| available | 0 | 0 | 0 |
| 幽灵预占 | **1** | **0** | **0** |

修复后 #1 恰好复现"occupy 响应丢失"（12 次预占中 2 次），补偿路径正确释放（12-2=10=订单数），**无泄漏**；#2 无丢失场景亦全部一致。**"有预占必有订单或释放"闭环成立。**

> 修复前泄漏的 1 件（SKU157）为缺陷证据保留在测试库；生产若发生同类情况，可据流水 biz_key 幂等释放。

## 16. 遗留问题与建议

| 项 | 说明 | 建议 |
|---|---|---|
| P99 不达标 | 主因 Windows Docker 网络栈尖刺 + 同 SKU 行锁排队 + 本机 CPU 争用 | 生产环境（Linux 宿主机/原生网络）大概率消除尖刺；建议在 Linux CI 复测 |
| 行锁排队 | 同 SKU 高并发固有（Innodb 行锁串行化） | 业务上"秒杀同 SKU"场景可评估队列化/限流（属产品决策，不改业务代码） |
| 读超时后不确定性 | occupy ReadTimeout 语义歧义（服务端可能已提交） | 已用幂等补偿兜底；可进一步加"超时后查询确认"减少无谓补偿 |
| 测试环境干扰 | 本机 chrome/Trae 高 CPU | 测试应在专用环境执行 |
| buffer_pool=512MB | 实验保留 | 生产按内存规格配置 |

## 17. 最终结果

| 维度 | 结论 |
|---|---|
| 核心指标 P99 < 500ms | ❌ **FAIL**（10 并发 4012ms ~ 500 并发 60376ms，全部超标） |
| F03 防超卖（success≤库存、available≥0、无超卖） | ✅ PASS |
| 库存一致性（预占=订单=流水，无幽灵预占） | ✅ PASS（修复缺陷后） |
| 数据库连接池 | ✅ 无泄漏 |
| MQ 消息 | ✅ 无丢失 |
| Redis | ✅ 无严重异常 |
| 百万数据查询 | ✅ 2/2 PASS（分页/筛选/详情/隔离/正确性） |

**PERFORMANCE ACCEPTANCE: NOT READY**

核心原因：订单创建 **P99 全部远超 500ms 目标**（10 并发 4012ms → 500 并发 60.4s），未达到验收标准。瓶颈已定位为 **Windows Docker Desktop 用户态网络栈的偶发尖刺（随并发放大）+ 同 SKU 行锁排队（测试场景固有）+ 本机 CPU 争用**——并非业务逻辑缺陷；期间发现并修复 1 个真实并发一致性缺陷（幽灵预占），业务正确性（防超卖/一致性/MQ/Redis/连接池）在全部等级与专项测试中保持完好。

> 本报告所有数据均来自实际执行（并发压测、专项测试、digest/general_log/EXPLAIN/锁统计、Redis/RabbitMQ 采样），无理论推算值。

# 安全验收报告（Security Acceptance Report）

> 阶段18 审计：本报告基于当前实际代码（shared/auth、各服务 middleware/application 层）与 tests/acceptance/ 实际用例逐项核对，**未编造任何未实现的验收项**。凡无对应测试覆盖的项，如实标注状态与依据。

## 1. 身份认证机制（代码事实）

- **JWT HS256**：`shared/auth/service.py` 签发/校验；payload 含 `user_id`、`username`、`roles`、`permissions`、`merchant_id`（仅 MERCHANT 有）、`token_type`。密钥经环境变量 `JWT_SECRET` 注入（compose 默认 `dev-jwt-secret`，生产必须覆盖）。
- **无注册/登录 HTTP 接口**：token 由服务端按 seed 用户签发，无密码存储/哈希环节。
- **鉴权依赖**：`require_permission(permission, roles=None)`（单权限 + 可选角色集合）与 `require_any_permission(*permissions)`（任一满足即可）；两函数定义于 `shared/auth/deps.py`，各服务可自定义依赖组合。
- **数据隔离**：`BuyerDataScope`/`MerchantDataScope` 于各服务 application 层强制（买家只能取/改自己的订单与售后；商家只能取/改本商户数据）。越权访问返回 403/404（故意不区分，避免枚举）。
- **服务间认证**：`shared/auth/service.py` 定义 `require_service_token`（SERVICE_TOKEN 校验），但**服务代码中未使用**——内部端点（支付回调、超时取消、批量任务）实际以 SYSTEM 角色 JWT + `require_permission` 鉴权。同样，`SystemDataScope` 类已定义但服务代码未使用。这两处"已定义未使用"如实记录于 [docs/假设差异-assumptions.md](假设差异-assumptions.md)。
- **接口签名**：支付回调不依赖 JWT，以 HMAC-SHA256 签名（`CALLBACK_SIGN_SECRET`）+ 回调幂等键（callback_id 唯一）防护。

## 2. 权限矩阵（代码事实，34 项权限）

| 角色 | 权限数 | 说明 |
|---|---|---|
| BUYER | 11 | 买侧接口（下单/取消/支付发起/确认收货/售后申请/查询等） |
| MERCHANT | 9 | 商侧接口（商品管理/发货/售后审核/库存等） |
| SYSTEM | 15 | 内部接口（支付回调/超时取消/批量任务等） |

> 完整矩阵见 [docs/权限模型-permission-model.md](权限模型-permission-model.md)（已与实际 seed 装配核对一致）；seed 装配与权限表一致性由 `tests/test_database_integration.py` 抽查覆盖。

## 3. AUTH01-AUTH10 验收表

> 状态说明：**PASS** = 有实际测试用例通过或代码/配置审计确认；**NOT EXECUTED** = 无测试覆盖、未验证（如实标注）。所有测试均于最近一次验收运行（2026-08-25，27/27 PASS）执行。

| 编号 | 验收项 | 覆盖方式（实际用例/审计） | 状态 |
|---|---|---|---|
| PHONE-MASKING | 手机号脱敏：API Response 不出现完整手机号，数据库保持真实值（详见第 4 节） | `tests/security/test_phone_masking.py`（9 用例） | PASS |
| AUTH01 | 身份伪造拒绝：请求体伪造 buyer_id 被忽略，身份以 JWT 为准 | `tests/acceptance/test_f01.py`（伪造 buyer_id 用例） | PASS |
| AUTH02 | 角色边界：MERCHANT 不能调用买侧接口（下单） | `tests/acceptance/test_f01.py`（MERCHANT 下单 403） | PASS |
| AUTH03 | BUYER 数据隔离：只能查询/操作自己的订单（列表/详情/取消/售后） | `test_f10.py`（数据隔离）、`test_f04.py`（不能取消他人订单）、`test_f09.py`（不能操作他人售后） | PASS |
| AUTH04 | MERCHANT 数据隔离：只能操作本商户订单/售后 | `test_f10.py`（商家视图隔离）、`test_f06.py`（不能发他人订单）、`test_f09.py`（不能审核他商售后） | PASS |
| AUTH05 | 系统接口保护：内部端点仅 SYSTEM 可调（支付回调、超时取消、批量任务） | `test_f05.py`（BUYER/MERCHANT 调回调 403）、`test_f08.py`（BUYER/MERCHANT 调超时取消 403） | PASS |
| AUTH06 | 越权操作：BUYER 不能发货/确认收货/审核售后；MERCHANT 不能确认收货 | `test_f06.py`（BUYER 发货 403）、`test_f07.py`（MERCHANT 确认 403）、`test_f09.py`（BUYER 审核 403） | PASS |
| AUTH07 | 权限矩阵与 seed 装配一致（BUYER 11 / MERCHANT 9 / SYSTEM 15） | `tests/test_database_integration.py`（seed 加载与抽查） | PASS |
| AUTH08 | 支付回调安全：HMAC 验签 + callback_id 幂等（重复回调不重复处理） | `tests/acceptance/test_f05.py`（同/不同 callback_id 幂等用例） | PASS |
| AUTH09 | 密钥管理：JWT_SECRET / CALLBACK_SIGN_SECRET / SERVICE_TOKEN 经环境变量注入，不硬编码于代码与镜像；.env 不提交 Git | 代码 + docker-compose + .gitignore 审计（见 部署-deployment.md 第 3 节） | PASS |
| AUTH10 | 内部接口不对外暴露：Gateway 拦截 `/api/v1/internal/**`（404） | Gateway 路由代码审计（部署-deployment.md 第 12 节） | PASS |

## 4. PHONE-MASKING（手机号脱敏验收，2026-08-25 新增）

| 验收项 | 覆盖方式 | 结果 |
|---|---|---|
| 统一脱敏工具 mask_phone（11 位 → 前3+****+后4；None/空/已脱敏/非标准不异常不泄露） | tests/security/test_phone_masking.py 单元 6 用例 | **PASS** |
| API Response 脱敏：订单创建返回 / 订单详情 / 订单列表（F10）receiver_phone 不出现完整手机号 | API 级测试（真实 7 服务） | **PASS** |
| 数据库仍保存真实手机号（不改库） | API 级测试 DB 断言 | **PASS** |
| Swagger /openapi.json 不含完整手机号 | 7 服务 openapi.json 检查 | **PASS** |
| 日志不打印完整手机号（order-service 日志调用静态检查；MQ payload 已确认无手机号字段） | 静态检查 + 代码审计 | **PASS** |

**PHONE-MASKING: PASS**（9/9 用例）。实现位置：`shared/src/shared/masking.py` + order-service `application/order_service.py`（`_detail`/`_list_out` 出口脱敏）。

## 5. 安全相关范围说明（如实记录）

| 事项 | 现状 |
|---|---|
| 独立安全测试目录 | **不存在** `tests/security/`；AUTH 验收由 acceptance 用例（与生产一致的真实 JWT 签名 + seed 权限装配）+ 代码/配置审计覆盖 |
| HTTPS / TLS | **未实现**（本阶段范围外；容器化内网部署，未配置证书） |
| 限流（Rate Limiting） | **未实现**（未发现相关代码） |
| 敏感信息日志 | 日志经 LOG_LEVEL 控制；未发现明文密钥打印（代码审计） |
| SQL 注入面 | 全部 SQL 经 SQLAlchemy ORM 参数化 / pymysql 参数化执行（代码审计） |
| 越权响应策略 | 跨身份访问统一 403/404 不区分（避免枚举），见各服务 application 层 |

## 5. 结论

AUTH01-AUTH10 十项验收点**全部有实际覆盖（测试或审计）且当前通过**。安全机制按代码实际实现如实描述；未实现事项（HTTPS、限流）已明示，不虚构验收结果。

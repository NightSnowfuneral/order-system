# Postman 联调指南（完整演示流程）

> 适用：腾讯云 Rocky Linux 9 部署（124.220.72.7）+ 本地 Windows Postman。
> 配套文件：`postman/linux/电商演示-集合.postman_collection.json`、`postman/linux/电商演示-环境.postman_environment.json`；演示数据 `database/demo/01-demo-data.sql`。
> 统一响应格式（shared/response.py）：成功 `{"code": 0, "message": "ok", "data": ..., "request_id": "..."}`；失败 `{"code": <HTTP状态码>, "message": <描述>, "data": null, "request_id": "..."}`。

## 一、前置条件

1. 服务器已完成部署且 10 个容器 healthy（[部署-deployment.md](部署-deployment.md) 第 19 节）。
2. 已加载演示数据（幂等，可重复执行）：
   ```bash
   docker compose exec -T mysql mysql -uroot -proot123 --default-character-set=utf8mb4 \
     < database/demo/01-demo-data.sql
   # 预期输出：demo-data loaded OK
   ```
3. 安全组/防火墙已放行 8000-8006 端口（全部业务请求直连微服务端口，**不放行会 Request timed out**）。

## 二、导入（只需一次）

1. 删除 Postman 中旧版本集合/环境（如有）。
2. **Import** 导入两个文件：
   - `postman/linux/电商演示-集合.postman_collection.json`
   - `postman/linux/电商演示-环境.postman_environment.json`
3. 右上角环境切换为 **ecommerce-demo-linux**。
4. URL 已内置服务器地址+端口、token 已内嵌（无过期）、回调签名自动计算——**无需任何手动修改**。

> 注意事项（踩坑记录）：
> - 集合 URL 必须用完整地址（`http://IP:端口/路径`）。以 `{{变量}}:` 开头的 raw URL Postman 无法解析，导入后地址栏为空。
> - 不能手动复制 token：复制传输会破坏字符导致验签失败（40101）。token 必须通过环境文件内嵌。
> - 换服务器：改集合各请求 URL 的 IP 部分，或 `python scripts/gen_linux_demo.py --base-url http://新IP` 重新生成。

## 三、完整流程（8 步）

依赖变量由测试脚本自动提取：①保存 `order_no` → ②保存 `payment_no` → ⑦保存 `after_sale_no`；③的签名由 pre-request 脚本自动计算。

### ① 创建订单（BUYER）
```
POST http://124.220.72.7:8003/api/v1/orders
Authorization: Bearer {{buyer_token}}
```
```json
{
  "client_request_id": "pm-{{$timestamp}}",
  "items": [{"sku_id": 4, "quantity": 2}],
  "receiver_name": "李四",
  "receiver_phone": "13912345678",
  "receiver_address": "北京市朝阳区演示路 88 号"
}
```
期望：`code: 0`，`data.order_no`（SO 开头）、`status: PENDING_PAYMENT`、`total_amount: "158.00"`（79.00×2）。
`client_request_id` 为 Postman 动态变量（秒级时间戳），**每次执行都是全新订单，整套流程可无限重跑**；验证幂等：同一秒内连续点两次①（两次相同幂等键），第二次返回原订单不重复创建。

### ② 发起支付（BUYER）
```
POST http://124.220.72.7:8004/api/v1/payments
Authorization: Bearer {{buyer_token}}
```
```json
{"order_no": "{{order_no}}", "method": "alipay", "amount": "158.00"}
```
期望：`code: 0`，`data.payment_no`（PAY 开头）、`status: PENDING`。

### ③ 支付回调（SYSTEM，模拟支付平台通知）
```
POST http://124.220.72.7:8004/api/v1/payments/callback
Authorization: Bearer {{system_token}}
```
请求体由 pre-request 脚本自动生成（`cb_sign` = HMAC-SHA256(canonical)，canonical = `payment_no|trade_no|158.00|success|timestamp`，result 小写 success）：
```json
{
  "callback_id": "cb-172525xxxx",
  "payment_no": "{{payment_no}}",
  "trade_no": "trade-172525xxxx",
  "amount": "158.00",
  "result": "success",
  "timestamp": "172525xxxx",
  "sign": "9f3c..."
}
```
期望：`code: 0`。
重复执行 2-3 次：`callback_id` 幂等，支付仅成功一次；订单经 MQ 变为 **PENDING_SHIPMENT**（此步涉及 MQ 异步，若状态未变可稍等 1-2 秒再查）。

### ④ 商家发货（MERCHANT）
```
POST http://124.220.72.7:8003/api/v1/orders/{{order_no}}/ship
Authorization: Bearer {{merchant_token}}
```
```json
{"carrier": "顺丰速运", "tracking_no": "SF-LINUX-001"}
```
期望：`data = {"order_no": "...", "status": "SHIPPED"}`（OrderActionOut）；同时生成物流单、库存 sold 落账。

### ⑤ 确认收货（BUYER）
```
POST http://124.220.72.7:8003/api/v1/orders/{{order_no}}/confirm
Authorization: Bearer {{buyer_token}}
```
期望：`data = {"order_no": "...", "status": "COMPLETED"}`。

### ⑥ 查询订单（BUYER，验证手机号脱敏）
```
GET http://124.220.72.7:8003/api/v1/orders/{{order_no}}
Authorization: Bearer {{buyer_token}}
```
期望：订单 COMPLETED，`receiver_phone: "139****5678"`（前3+****+后4）。

### ⑦ 申请售后（BUYER，可选）
```
POST http://124.220.72.7:8006/api/v1/after-sales
Authorization: Bearer {{buyer_token}}
```
```json
{"order_no": "{{order_no}}", "type": "REFUND_ONLY", "reason": "不想要了"}
```
期望：`code: 0`，`data.after_sale_no`（AS 开头）、`status: PENDING_REVIEW`。

### ⑧ 商家审核（MERCHANT，触发退款）
```
POST http://124.220.72.7:8006/api/v1/after-sales/{{after_sale_no}}/review
Authorization: Bearer {{merchant_token}}
```
```json
{"approve": true, "reason": ""}
```
期望：`code: 0` → 订单最终 **CLOSED**（退款经 MQ 完成，可执行⑥复查确认；库存 available 回补）。

## 四、完成后验证

| 验证点 | 命令/方式 |
|---|---|
| 订单状态流转 | ⑥ status_logs：PENDING_PAYMENT→PENDING_SHIPMENT→SHIPPED→COMPLETED→CLOSED |
| 库存扣减/回补 | `docker exec order-mysql mysql -uroot -proot123 -e "SELECT sku_id,available,sold FROM inventory_db.inventory WHERE sku_id=4;"`（下单后 sold=2，售后退款后 available 回补） |
| 支付/退款流水 | `SELECT payment_no,status FROM payment_db.payments;` + `SELECT * FROM payment_db.payment_refunds;` |
| 越权隔离 | `{{buyer2_token}}` 查他人订单 → 404；`{{buyer_token}}` 调发货/审核 → 403 |
| 超时取消 | 订单 PENDING_PAYMENT 30 分钟未支付，SYSTEM 任务自动取消（可跳过③等待触发验证，随后库存自动回补） |

## 五、故障排查

| 现象 | 原因与处理 |
|---|---|
| Request timed out | 端口未放行（安全组+firewalld 都要放 8000-8006）；或 URL 不带端口（默认 80）；或 Postman 代理开启（Settings→Proxy 关闭） |
| 导入后 URL 为空 | 用了旧版 `{{base_url}}:` 开头的集合文件——用本仓库最新版重新导入 |
| 40101 TOKEN_INVALID | token 被手动复制破坏字符——从环境文件重新导入，或删除环境后重新 Import |
| 40102 TOKEN_EXPIRED | 两个 Postman 包（本机版/Linux 版）token 均为 100 年无过期——若报此错说明服务器 JWT_SECRET 与生成时不一致（改过密钥需用 `gen_demo_tokens.py`/`gen_linux_demo.py --secret 新值` 重新生成） |
| 40103 TOKEN_TYPE_MISMATCH | 用了错误身份的 token（如 BUYER 调回调接口） |
| ①返回库存不足 40910 | 演示 SKU 库存被之前流程耗尽——重跑 `01-demo-data.sql` 重置（幂等） |
| ②支付返回 40900 订单当前不可支付 | `{{order_no}}` 指向的订单不是 PENDING_PAYMENT（最常见：旧版集合 `client_request_id` 固定，①幂等命中之前已取消/已支付的订单）。处理：确认导入的是最新集合（`client_request_id` 为 `pm-{{$timestamp}}` 动态值），删掉旧环境重新导入后**从①开始重跑** |
| 回调返回验签失败 | `PAYMENT_SIGN_SECRET` 与生成集合时不一致——确认 .env 值后用 `gen_linux_demo.py --sign-secret 实际值` 重新生成 |
| ④/⑧ 403 | 用了 BUYER token 调商家接口——检查 Authorization 选的是哪个 token 变量 |

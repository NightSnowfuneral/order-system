"""生成 Postman Collection + Environment 文件（导入即用，避免手动复制 token）。

从 .demo_tokens.env 读取 4 个身份 token，生成:
  postman/ecommerce-demo.postman_collection.json  （8 个请求，含签名/提取脚本）
  postman/ecommerce-demo.postman_environment.json（环境变量，token 内嵌）
用法: python scripts/gen_postman_files.py  （token 100 年无过期；重新生成仅用于换 JWT_SECRET 等场景）
"""
import json
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# ---------------- 读取 token ----------------
tokens = {}
for line in (ROOT / ".demo_tokens.env").read_text(encoding="utf-8").strip().splitlines():
    k, v = line.split("=", 1)
    tokens[k] = v.strip()

BUYER = tokens["BUYER_TOKEN"]
BUYER2 = tokens["BUYER2_TOKEN"]
MERCHANT = tokens["MERCHANT_TOKEN"]
SYSTEM = tokens["SYSTEM_TOKEN"]

# ---------------- 公共结构 ----------------
def req(name, method, url, body=None, token_var=None, pre=None, test=None):
    item = {
        "name": name,
        "request": {
            "method": method,
            "header": [{"key": "Content-Type", "value": "application/json"}],
            # 只给 raw，由 Postman 自动解析 host/port/path（避免端口丢失回退到 :80）
            "url": {"raw": url},
        },
    }
    if body is not None:
        item["request"]["body"] = {"mode": "raw", "raw": body}
    if token_var:
        item["request"]["auth"] = {
            "type": "bearer",
            "bearer": [{"key": "token", "value": f"{{{{{token_var}}}}}", "type": "string"}],
        }
    events = []
    if pre:
        events.append({"listen": "prerequest", "script": {"exec": pre, "type": "text/javascript"}})
    if test:
        events.append({"listen": "test", "script": {"exec": test, "type": "text/javascript"}})
    if events:
        item["event"] = events
    return item

EXTRACT_ORDER = [
    'const d = pm.response.json();',
    'if (d.code === 0) { pm.environment.set("order_no", d.data.order_no); }',
]
EXTRACT_PAYMENT = [
    'const d = pm.response.json();',
    'if (d.code === 0) { pm.environment.set("payment_no", d.data.payment_no); }',
]
EXTRACT_AFTER_SALE = [
    'const d = pm.response.json();',
    'if (d.code === 0) { pm.environment.set("after_sale_no", d.data.after_sale_no); }',
]
CB_PRE = [
    'const ts = Math.floor(Date.now()/1000);',
    'const trade_no = "trade-" + Date.now();',
    'const canonical = `${pm.environment.get("payment_no")}|${trade_no}|198.00|success|${ts}`;',
    'pm.environment.set("cb_id", "cb-" + Date.now());',
    'pm.environment.set("cb_trade_no", trade_no);',
    'pm.environment.set("cb_ts", String(ts));',
    'pm.environment.set("cb_sign", CryptoJS.HmacSHA256(canonical, "dev-callback-sign-secret").toString(CryptoJS.enc.Hex));',
]

items = [
    req("① 创建订单", "POST", "http://127.0.0.1:8003/api/v1/orders",
        body=json.dumps({
            "client_request_id": "pm-{{$timestamp}}",
            "items": [{"sku_id": 1, "quantity": 2}],
            "receiver_name": "张三",
            "receiver_phone": "13800138000",
            "receiver_address": "上海市浦东新区测试路1号",
        }, ensure_ascii=False),
        token_var="buyer_token", test=EXTRACT_ORDER),
    req("② 发起支付", "POST", "http://127.0.0.1:8004/api/v1/payments",
        body='{"order_no": "{{order_no}}", "method": "alipay", "amount": "198.00"}',
        token_var="buyer_token", test=EXTRACT_PAYMENT),
    req("③ 支付回调（SYSTEM）", "POST", "http://127.0.0.1:8004/api/v1/payments/callback",
        body=json.dumps({
            "callback_id": "{{cb_id}}",
            "payment_no": "{{payment_no}}",
            "trade_no": "{{cb_trade_no}}",
            "amount": "198.00",
            "result": "success",
            "timestamp": "{{cb_ts}}",
            "sign": "{{cb_sign}}",
        }, ensure_ascii=False),
        token_var="system_token", pre=CB_PRE),
    req("④ 商家发货", "POST", "http://127.0.0.1:8003/api/v1/orders/{{order_no}}/ship",
        body=json.dumps({"carrier": "顺丰速运", "tracking_no": "SF-2026082501"}, ensure_ascii=False),
        token_var="merchant_token"),
    req("⑤ 确认收货", "POST", "http://127.0.0.1:8003/api/v1/orders/{{order_no}}/confirm",
        token_var="buyer_token"),
    req("⑥ 查询订单（验证脱敏）", "GET", "http://127.0.0.1:8003/api/v1/orders/{{order_no}}",
        token_var="buyer_token"),
    req("⑦ 申请售后（可选）", "POST", "http://127.0.0.1:8006/api/v1/after-sales",
        body=json.dumps({"order_no": "{{order_no}}", "type": "REFUND_ONLY", "reason": "不想要了"}, ensure_ascii=False),
        token_var="buyer_token", test=EXTRACT_AFTER_SALE),
    req("⑧ 商家审核（可选）", "POST", "http://127.0.0.1:8006/api/v1/after-sales/{{after_sale_no}}/review",
        body=json.dumps({"approve": True, "reason": ""}, ensure_ascii=False),
        token_var="merchant_token"),
]

collection = {
    "info": {
        "_postman_id": uuid.uuid4().hex,
        "name": "ecommerce-demo",
        "description": "电商订单履约系统演示流程（①创建订单→②支付→③回调→④发货→⑤确认收货→⑥查询；⑦⑧售后退款）",
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
    },
    "item": items,
    "variable": [],
}

env = {
    "id": uuid.uuid4().hex,
    "name": "ecommerce-demo",
    "values": [
        {"key": "buyer_token", "value": BUYER, "enabled": True},
        {"key": "buyer2_token", "value": BUYER2, "enabled": True},
        {"key": "merchant_token", "value": MERCHANT, "enabled": True},
        {"key": "system_token", "value": SYSTEM, "enabled": True},
        {"key": "order_no", "value": "", "enabled": True},
        {"key": "payment_no", "value": "", "enabled": True},
        {"key": "after_sale_no", "value": "", "enabled": True},
        {"key": "cb_id", "value": "", "enabled": True},
        {"key": "cb_trade_no", "value": "", "enabled": True},
        {"key": "cb_ts", "value": "", "enabled": True},
        {"key": "cb_sign", "value": "", "enabled": True},
    ],
    "_postman_variable_scope": "environment",
}

out_dir = ROOT / "postman"
out_dir.mkdir(exist_ok=True)
(col_dir := out_dir / "ecommerce-demo.postman_collection.json").write_text(
    json.dumps(collection, ensure_ascii=False, indent=2), encoding="utf-8")
(env_dir := out_dir / "ecommerce-demo.postman_environment.json").write_text(
    json.dumps(env, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"已生成: {col_dir}")
print(f"已生成: {env_dir}")
print("导入方法: Postman → Import → 选择这两个文件 → 右上角环境选 ecommerce-demo")

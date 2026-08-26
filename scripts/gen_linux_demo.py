"""生成 Linux 部署演示包（独立文件，不改动现有内容）：
  1. Linux演示Token.env                          —— 无过期 token（exp=100 年，等效永不过期）
  2. postman/linux/电商演示-集合.postman_collection.json   —— Postman 集合（URL 完整硬编码，含端口）
  3. postman/linux/电商演示-环境.postman_environment.json —— Postman 环境（token 内嵌 + base_url）

用法：
  python scripts/gen_linux_demo.py                # JWT_SECRET=dev-jwt-secret，base_url=http://124.220.72.7
  python scripts/gen_linux_demo.py --secret xxx   # Linux 上若修改了 JWT_SECRET 则传入实际值
  python scripts/gen_linux_demo.py --base-url http://127.0.0.1   # 本机调试用

说明：
  - 对应 database/demo/01-demo-data.sql 的演示数据（sku_id 4-7、buyer003、merchant002）
  - token 无需手工复制：Postman 环境文件内嵌，Import 即用
  - 集合 URL 用完整地址（Postman 无法解析以 {{变量}}: 开头的 raw URL，导入后地址栏为空）
  - 换服务器：改集合 URL（或 --base-url 重新生成）
"""
import argparse
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared" / "src"))

from shared.auth import USER_TOKEN, create_token  # noqa: E402

BUYER_PERMS = [
    "product:view", "order:create", "order:view_self", "order:cancel_self",
    "order:confirm_self", "payment:create", "payment:view_self",
    "logistics:view_self", "after_sale:create", "after_sale:return_ship",
    "after_sale:view_self",
]
MERCHANT_PERMS = [
    "product:create", "product:update", "product:view", "inventory:view",
    "inventory:adjust", "order:view_merchant", "order:ship",
    "after_sale:audit", "after_sale:receive",
]
SYSTEM_PERMS = [
    "inventory:reserve", "inventory:release", "inventory:confirm",
    "order:cancel", "order:confirm", "order:view", "payment:callback",
    "logistics:create", "logistics:view", "logistics:sync", "system:job",
    "system:mq", "system:sync", "order:refund", "payment:refund",
]

EXPIRES = 365 * 24 * 3600 * 100  # 100 年，等效无过期

IDENTITIES = [
    ("buyer001", 1, ["BUYER"], BUYER_PERMS, None),
    ("buyer003", 3, ["BUYER"], BUYER_PERMS, None),          # SQL 演示用户
    ("merchant001", 1001, ["MERCHANT"], MERCHANT_PERMS, 1001),
    ("merchant002", 2001, ["MERCHANT"], MERCHANT_PERMS, 2001),  # SQL 演示用户
    ("system", 999, ["SYSTEM"], SYSTEM_PERMS, None),
]
TOKEN_KEYS = {"buyer001": "buyer_token", "buyer003": "buyer2_token",
              "merchant001": "merchant_token", "merchant002": "merchant2_token",
              "system": "system_token"}


def make_tokens(secret: str) -> dict[str, str]:
    out = {}
    for username, uid, roles, perms, merchant_id in IDENTITIES:
        out[TOKEN_KEYS[username]] = create_token(
            {"user_id": uid, "username": username, "roles": list(roles),
             "permissions": list(perms), "merchant_id": merchant_id,
             "token_type": USER_TOKEN},
            secret, expires_in=EXPIRES,
        )
    return out


# ---------------- Postman 结构 ----------------
def req(name, method, url, body=None, token_var=None, pre=None, test=None):
    item = {
        "name": name,
        "request": {
            "method": method,
            "header": [{"key": "Content-Type", "value": "application/json"}],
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
# 金额 158.00 = sku_id 4（充电宝 ¥79.00）x 2
def cb_pre(sign_secret: str) -> list[str]:
    return [
        'const ts = Math.floor(Date.now()/1000);',
        'const trade_no = "trade-" + Date.now();',
        'const canonical = `${pm.environment.get("payment_no")}|${trade_no}|158.00|success|${ts}`;',
        'pm.environment.set("cb_id", "cb-" + Date.now());',
        'pm.environment.set("cb_trade_no", trade_no);',
        'pm.environment.set("cb_ts", String(ts));',
        f'pm.environment.set("cb_sign", CryptoJS.HmacSHA256(canonical, "{sign_secret}").toString(CryptoJS.enc.Hex));',
    ]


def build_collection(sign_secret: str, base_url: str):
    """URL 用完整地址（Postman 无法解析以 {{变量}}: 开头的 raw URL，导入后地址栏为空）"""
    base = base_url.rstrip("/")
    items = [
        req("① 创建订单", "POST", f"{base}:8003/api/v1/orders",
            body=json.dumps({
                "client_request_id": "pm-{{$timestamp}}",
                "items": [{"sku_id": 4, "quantity": 2}],
                "receiver_name": "李四",
                "receiver_phone": "13912345678",
                "receiver_address": "北京市朝阳区演示路 88 号",
            }, ensure_ascii=False),
            token_var="buyer_token", test=EXTRACT_ORDER),
        req("② 发起支付", "POST", f"{base}:8004/api/v1/payments",
            body='{"order_no": "{{order_no}}", "method": "alipay", "amount": "158.00"}',
            token_var="buyer_token", test=EXTRACT_PAYMENT),
        req("③ 支付回调（SYSTEM）", "POST", f"{base}:8004/api/v1/payments/callback",
            body=json.dumps({
                "callback_id": "{{cb_id}}", "payment_no": "{{payment_no}}",
                "trade_no": "{{cb_trade_no}}", "amount": "158.00",
                "result": "success", "timestamp": "{{cb_ts}}", "sign": "{{cb_sign}}",
            }, ensure_ascii=False),
            token_var="system_token", pre=cb_pre(sign_secret)),
        req("④ 商家发货", "POST", f"{base}:8003/api/v1/orders/{{order_no}}/ship",
            body=json.dumps({"carrier": "顺丰速运", "tracking_no": "SF-LINUX-001"}, ensure_ascii=False),
            token_var="merchant_token"),
        req("⑤ 确认收货", "POST", f"{base}:8003/api/v1/orders/{{order_no}}/confirm",
            token_var="buyer_token"),
        req("⑥ 查询订单（验证脱敏）", "GET", f"{base}:8003/api/v1/orders/{{order_no}}",
            token_var="buyer_token"),
        req("⑦ 申请售后（可选）", "POST", f"{base}:8006/api/v1/after-sales",
            body=json.dumps({"order_no": "{{order_no}}", "type": "REFUND_ONLY", "reason": "不想要了"}, ensure_ascii=False),
            token_var="buyer_token", test=EXTRACT_AFTER_SALE),
        req("⑧ 商家审核（可选）", "POST", f"{base}:8006/api/v1/after-sales/{{after_sale_no}}/review",
            body=json.dumps({"approve": True, "reason": ""}, ensure_ascii=False),
            token_var="merchant_token"),
    ]
    return {
        "info": {
            "_postman_id": uuid.uuid4().hex,
            "name": "ecommerce-demo-linux",
            "description": "Linux 部署演示流程（数据来自 database/demo/01-demo-data.sql；token 无过期；URL 已含服务器地址与端口，换服务器需改 URL）",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "item": items,
        "variable": [],
    }


def build_env(tokens: dict[str, str], base_url: str):
    values = [
        {"key": "base_url", "value": base_url, "enabled": True},
    ] + [
        {"key": k, "value": v, "enabled": True} for k, v in tokens.items()
    ] + [
        {"key": "order_no", "value": "", "enabled": True},
        {"key": "payment_no", "value": "", "enabled": True},
        {"key": "after_sale_no", "value": "", "enabled": True},
        {"key": "cb_id", "value": "", "enabled": True},
        {"key": "cb_trade_no", "value": "", "enabled": True},
        {"key": "cb_ts", "value": "", "enabled": True},
        {"key": "cb_sign", "value": "", "enabled": True},
    ]
    return {
        "id": uuid.uuid4().hex,
        "name": "ecommerce-demo-linux",
        "values": values,
        "_postman_variable_scope": "environment",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 Linux 部署演示包（token + Postman 文件）")
    parser.add_argument("--secret", default="dev-jwt-secret",
                        help="JWT_SECRET（Linux 上若修改过 .env 请传入实际值）")
    parser.add_argument("--base-url", default="http://124.220.72.7",
                        help="Linux 服务器地址（Postman 环境 base_url 默认值；本机调试时传 http://127.0.0.1）")
    parser.add_argument("--sign-secret", default="dev-callback-sign-secret",
                        help="PAYMENT_SIGN_SECRET（Linux 上若修改过 .env 请传入实际值）")
    args = parser.parse_args()

    tokens = make_tokens(args.secret)

    # 1) Linux演示Token.env（LF 换行，Linux 可直接使用）
    env_file = ROOT / "Linux演示Token.env"
    with open(env_file, "w", encoding="utf-8", newline="\n") as f:
        for k, v in tokens.items():
            f.write(f"{k}={v}\n")

    # 2) Postman collection + environment
    out_dir = ROOT / "postman" / "linux"
    out_dir.mkdir(parents=True, exist_ok=True)
    col_path = out_dir / "电商演示-集合.postman_collection.json"
    env_path = out_dir / "电商演示-环境.postman_environment.json"
    col_path.write_text(json.dumps(build_collection(args.sign_secret, args.base_url), ensure_ascii=False, indent=2), encoding="utf-8")
    env_path.write_text(json.dumps(build_env(tokens, args.base_url), ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"已生成（JWT_SECRET={args.secret}，token 有效期 100 年）:")
    print(f"  {env_file}")
    print(f"  {col_path}")
    print(f"  {env_path}")
    print("使用: Postman Import 两个 json → 环境选 电商演示 → base_url 改为服务器 IP")


if __name__ == "__main__":
    main()

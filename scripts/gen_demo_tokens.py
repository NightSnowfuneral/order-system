"""生成演示用身份 token（对应 Docker 容器内实际运行的 seed 用户与密钥）。

容器 JWT_SECRET=dev-jwt-secret（.env.example 默认值）；本系统无登录接口，
token 由服务端签发，此脚本按生产同一套代码（shared.auth.create_token）
以 seed 用户身份签发，写入 .demo_tokens.env，供本地 curl 演示使用。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared" / "src"))

from shared.auth import USER_TOKEN, create_token  # noqa: E402

JWT_SECRET = "dev-jwt-secret"
EXPIRES = 365 * 24 * 3600 * 100  # 100 年，等效无过期（随时可测试，无需重复生成）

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


def _token(uid: int, username: str, roles, permissions, merchant_id=None) -> str:
    return create_token(
        {"user_id": uid, "username": username, "roles": list(roles),
         "permissions": list(permissions), "merchant_id": merchant_id,
         "token_type": USER_TOKEN},
        JWT_SECRET, expires_in=EXPIRES,
    )


def main() -> None:
    tokens = {
        "BUYER_TOKEN": _token(1, "buyer001", ["BUYER"], BUYER_PERMS),
        "BUYER2_TOKEN": _token(2, "buyer002", ["BUYER"], BUYER_PERMS),
        "MERCHANT_TOKEN": _token(1001, "merchant001", ["MERCHANT"], MERCHANT_PERMS, merchant_id=1001),
        "SYSTEM_TOKEN": _token(999, "system", ["SYSTEM"], SYSTEM_PERMS),
    }
    out = ROOT / ".demo_tokens.env"
    lines = [f"{k}={v}" for k, v in tokens.items()]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已写入 {out}（有效期 {EXPIRES}s）：")
    for k, v in tokens.items():
        print(f"  {k} = {v[:50]}...")


if __name__ == "__main__":
    main()

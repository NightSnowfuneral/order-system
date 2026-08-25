"""回调签名（模拟第三方支付回调）：HMAC-SHA256。

不接真实第三方（需求 5.4）：本地按统一规范签名/验签，保证回调链路完整：
1. 签名规范串 = payment_no|trade_no|amount|result|timestamp（constants.build_callback_payload）
2. sign = HMAC-SHA256(callback_sign_secret, 规范串) 十六进制
3. 验签失败 → 拒绝处理；timestamp 超出时间窗 → 拒绝（防重放）
"""
import hmac
import hashlib
import time

from app.domain.constants import CALLBACK_TIMESTAMP_WINDOW


def sign_callback(secret: str, canonical: str) -> str:
    """计算回调签名（测试与模拟第三方共用）。"""
    return hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()


def verify_signature(secret: str, canonical: str, signature: str) -> bool:
    """恒定时间比较验签。"""
    expected = sign_callback(secret, canonical)
    return hmac.compare_digest(expected, signature or "")


def verify_timestamp(timestamp: int) -> bool:
    """时间戳在 ±时间窗内（防重放）。"""
    return abs(int(time.time()) - int(timestamp)) <= CALLBACK_TIMESTAMP_WINDOW

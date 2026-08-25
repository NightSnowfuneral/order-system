"""回调签名单元测试：签名/验签正确性、错误签名拒绝、时间窗校验。"""
import time

from app.domain.constants import build_callback_payload
from app.domain.signature import sign_callback, verify_signature, verify_timestamp

SECRET = "test-callback-sign-secret"


def test_sign_and_verify_roundtrip():
    """同一密钥签名后可验证通过。"""
    canonical = build_callback_payload("PAY001", "TRADE001", "99.00", "success", 1728000000)
    sig = sign_callback(SECRET, canonical)
    assert verify_signature(SECRET, canonical, sig)


def test_wrong_secret_or_signature_rejected():
    """密钥不符 / 签名被篡改 → 验签失败。"""
    canonical = build_callback_payload("PAY001", "TRADE001", "99.00", "success", 1728000000)
    sig = sign_callback(SECRET, canonical)
    assert not verify_signature("another-secret", canonical, sig)
    assert not verify_signature(SECRET, canonical, sig[:-4] + "0000")  # 篡改
    assert not verify_signature(SECRET, canonical, "")


def test_canonical_sensitive_to_fields():
    """任一字段变化 → 签名失效（防篡改）。"""
    base = build_callback_payload("PAY001", "TRADE001", "99.00", "success", 1728000000)
    sig = sign_callback(SECRET, base)
    for tampered in [
        build_callback_payload("PAY002", "TRADE001", "99.00", "success", 1728000000),
        build_callback_payload("PAY001", "TRADE002", "99.00", "success", 1728000000),
        build_callback_payload("PAY001", "TRADE001", "99.01", "success", 1728000000),
        build_callback_payload("PAY001", "TRADE001", "99.00", "failed", 1728000000),
        build_callback_payload("PAY001", "TRADE001", "99.00", "success", 1728000001),
    ]:
        assert not verify_signature(SECRET, tampered, sig)


def test_timestamp_window():
    """时间戳在 ±300s 窗口内通过，超窗拒绝（防重放）。"""
    now = int(time.time())
    assert verify_timestamp(now)
    assert verify_timestamp(now + 290)
    assert verify_timestamp(now - 290)
    assert not verify_timestamp(now + 301)
    assert not verify_timestamp(now - 301)

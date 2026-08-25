"""敏感数据脱敏工具（阶段18：手机号脱敏）。

原则（需求：安全/数据保护能力补充，不改变业务规则）：
- 数据库保存真实手机号，业务内部使用真实值；
- 仅对外 API Response 出口脱敏（application 层构造 Response 时调用）；
- 非标准输入不抛异常、不泄露完整号码。
"""

from __future__ import annotations

import re

__all__ = ["mask_phone"]

_MASK = "****"
# 中国内地 11 位手机号；已脱敏格式特征（含掩码）
_NON_DIGIT = re.compile(r"\D")


def mask_phone(phone: str | None) -> str | None:
    """对手机号脱敏：保留前 3 位、隐藏中间 4 位、保留后 4 位。

    规则：
    - None → None；空字符串 → 空字符串；
    - 已含掩码（如 ``138****5678``）→ 原样返回，不重复处理；
    - 11 位数字（含 +86/空格/横线等分隔符，自动提取数字）：``13812345678`` → ``138****5678``；
    - 非标准长度：不抛异常、不泄露完整号码——数字位 ≥ 8 同样按
      前 3 + **** + 后 4 脱敏，其余全部掩码（``****``）。
    """
    if phone is None:
        return None
    phone = str(phone)
    if phone == "":
        return ""
    if _MASK in phone:  # 已脱敏：不再次处理
        return phone

    digits = _NON_DIGIT.sub("", phone)
    if digits.startswith("0086"):
        digits = digits[4:]  # 剥掉 0086 前缀（14 位 → 11 位）
    elif digits.startswith("86") and len(digits) == 13:
        digits = digits[2:]  # 剥掉 +86 前缀（13 位 → 11 位）
    if len(digits) >= 8:
        return f"{digits[:3]}{_MASK}{digits[-4:]}"
    if len(phone) >= 8:
        # 数字位不足但原始文本够长（例如分隔符较多）：按原始文本脱敏
        return f"{phone[:3]}{_MASK}{phone[-4:]}"
    return _MASK

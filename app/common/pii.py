"""PII 脱敏：写入日志、Trace、回复之前统一处理（UK GDPR 数据最小化，见 P-PRV-001）。"""
from __future__ import annotations

import re

_UK_MOBILE = re.compile(r"(?:\+44\s?7\d{3}|\b07\d{3})\s?\d{3}\s?(\d{3})\b")
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_CARD = re.compile(r"\b(?:\d[ -]?){12,15}(\d{4})\b")
_CVV = re.compile(r"(安全码|CVV|CVC|CV2)(\s*[:：是为]?\s*)\d{3,4}\b", re.I)


def mask_pii(text: str) -> str:
    """手机号只保留后四位，邮箱只保留首字母和域名，银行卡号只保留后四位，卡片安全码整段遮盖。"""
    if not text:
        return text
    text = _CARD.sub(lambda m: f"**** **** **** {m.group(1)}", text)
    text = _CVV.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    text = _UK_MOBILE.sub(lambda m: f"手机尾号 {m.group(0).replace(' ', '')[-4:]}", text)
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    return text


def mask_obj(obj):
    """递归脱敏 dict / list 里的字符串。"""
    if isinstance(obj, str):
        return mask_pii(obj)
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(v) for v in obj]
    return obj

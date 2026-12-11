"""日志与观测共用的 PII 脱敏。

只用于导出/落日志，不改回答正文；身份证、手机号等一旦写进日志或 Langfuse，
后续很难清理，所以在边界统一替换成占位符。
"""

from __future__ import annotations

import re
from typing import Any

from kb.common.config import settings

_PII_PATTERNS = (
    # 身份证、手机号先换掉，后面的长数字规则不会把占位符再切一次
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[身份证]"),
    (re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}(?!\d)"), "[手机号]"),
    (re.compile(r"(?<!\d)0\d{2,3}[- ]?\d{7,8}(?!\d)"), "[电话]"),
    (re.compile(r"(?<![A-Za-z0-9])(?:[EeGg]\d{8}|[Pp]\d{7})(?![A-Za-z0-9])"), "[护照]"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[银行卡]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[邮箱]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
)


def redact_text(text: str) -> str:
    """替换结构化 PII 与配置的额外敏感词；地址/NER 不在这里硬做。"""
    for term in _extra_terms():
        text = text.replace(term, "[敏感词]")
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _extra_terms() -> list[str]:
    """配置里的姓名/项目名；至少 2 个字符，纯数字交给结构化规则。"""
    terms = re.split(r"[,，]", settings.pii_extra_terms)
    return [term.strip() for term in terms if len(term.strip()) >= 2 and not term.strip().isdigit()]


def redact_value(value: Any) -> Any:
    """递归脱敏 dict / list / tuple，非字符串原样返回。"""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(key): redact_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    return value

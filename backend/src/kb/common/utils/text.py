"""中文/英文混合切词：索引与查询共用同一套口径。"""

from __future__ import annotations

import re

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")

MAX_QUERY_TERMS = 32


def token_counts(text: str) -> dict[str, int]:
    """切词并计数：中文按 2-gram（单字保留），数字/字母按整词并统一小写。"""
    counts: dict[str, int] = {}
    for run in _CJK.findall(text):
        tokens = [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
    for word in _WORD.findall(text):
        if len(word) < 2:
            continue
        token = word.lower()
        counts[token] = counts.get(token, 0) + 1
    return counts


def query_terms(text: str) -> list[str]:
    """查询词项：与索引同一切法，按出现顺序去重并限制条数。"""
    terms: list[str] = []
    seen: set[str] = set()
    for token in token_counts(text):
        if token in seen:
            continue
        seen.add(token)
        terms.append(token)
        if len(terms) >= MAX_QUERY_TERMS:
            break
    return terms

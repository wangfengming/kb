"""检索结果的数据结构：召回、融合与展示共用。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

SearchStatus = Literal["ok", "no_match", "weak", "degraded", "unavailable"]


class RecallState(StrEnum):
    """召回可用性及其面向用户的说明。"""

    COMPLETE = ""
    KEYWORD_ONLY = "向量不可用，已降级为关键词"
    VECTOR_ONLY = "关键词不可用"
    UNAVAILABLE = "关键词和向量召回均不可用"


@dataclass
class Hit:
    """一个召回切片。"""

    id: int
    doc_id: str
    doc_name: str
    page: int | None
    heading_path: str | None
    text: str
    parent_text: str | None
    score: float
    # 仅记录向量余弦相似度，缺少向量命中时用 0，供检索页控制分数展示。
    similarity: float = 0.0
    # 文档内顺序：收尾类问题靠它定位“事件之后”的原文
    ord: int = 0


@dataclass
class SearchOutcome:
    """一次检索的结果与可展示的降级说明。"""

    hits: list[Hit]
    summary: str
    reranked: bool = False
    # 收尾类问题补读进证据的后文块数；0 表示没有补读
    follow_up: int = 0
    status: SearchStatus = "ok"


@dataclass
class SearchResults:
    """检索页要用的结果：命中切片、降级说明与高亮词。"""

    hits: list[Hit]
    summary: str
    terms: list[str]
    reranked: bool = False

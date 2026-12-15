"""检索结果的数据结构：召回、融合与展示共用。"""

from __future__ import annotations

from dataclasses import dataclass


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
    # 向量命中是余弦相似度，关键词命中是 BM25 分数；两者量纲不同，
    # 只有向量命中参与 retrieval_min_similarity 过滤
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


@dataclass
class SearchResults:
    """检索页要用的结果：命中切片、降级说明与高亮词。"""

    hits: list[Hit]
    summary: str
    terms: list[str]
    reranked: bool = False

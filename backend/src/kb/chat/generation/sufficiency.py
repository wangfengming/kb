"""检索充分性：把「证据够不够」变成循环层可读的事实。

只判定代码算得出来的三种情况——本轮全部 0 命中、重复同一条检索、多跳计划覆盖不足；
语义级判断需要额外一次模型调用，边际成本高于它带来的收益。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kb.retrieval.types import SearchStatus


@dataclass(frozen=True)
class RetrievalFact:
    """一次检索类工具调用的事实；只记判定充分性用得上的字段。"""

    query: str
    hits: int
    # 文档内检索与整篇读取也算动作，但不参与「重复查询」判定：不同文档可以用同一个词
    is_document_read: bool = False
    status: SearchStatus = "ok"
    limit: int | None = None


@dataclass
class RetrievalLedger:
    """一轮回答内的检索流水：由工具追加，循环层按轮次切片读取。"""

    facts: list[RetrievalFact] = field(default_factory=list)

    def add(self, fact: RetrievalFact) -> None:
        self.facts.append(fact)


def check(
    current: list[RetrievalFact],
    earlier: list[RetrievalFact],
    sub_questions: list[str],
) -> str | None:
    """返回证据不足的原因；None 表示没有可判定的不足。

    current 是本轮刚执行的事实，earlier 是此前各轮的，用于识别重复查询。
    """
    if current and all(fact.hits == 0 for fact in current):
        if any(fact.status in {"degraded", "unavailable"} for fact in current):
            return "本轮检索未完整执行，暂无法确认知识库是否有相关资料"
        if any(fact.status == "weak" for fact in current):
            return "本轮候选证据的相关性不足"
        return "本轮没有命中任何切片"

    seen = {_search_key(fact) for fact in earlier if _is_search(fact)}
    for fact in current:
        if not _is_search(fact):
            continue
        key = _search_key(fact)
        if key in seen:
            return "同一条查询已经查过"
        seen.add(key)

    facts = earlier + current
    # 扩大同一查询的召回量可能拿到新证据，但仍只覆盖同一个查询目标。
    issued = len({normalize(fact.query) for fact in facts if _is_search(fact)}) + sum(
        1 for fact in facts if fact.is_document_read
    )
    hits = sum(fact.hits for fact in facts)
    # 一次知识库动作都没有时多半是走联网，计划覆盖交给联网那一轮；
    # 动作数与命中数都够时也不催：一条对比查询同时命中两边是正常的。
    if sub_questions and 0 < issued < len(sub_questions) and hits < len(sub_questions):
        return (
            f"计划有 {len(sub_questions)} 个子问题，目前只发起 {issued} 次检索、拿到 {hits} 处证据"
        )
    return None


def _is_search(fact: RetrievalFact) -> bool:
    attempted = fact.status in {"degraded", "unavailable"} and fact.hits == 0
    return not fact.is_document_read and bool(fact.query) and not attempted


def _search_key(fact: RetrievalFact) -> tuple[str, int | None]:
    return normalize(fact.query), fact.limit


def normalize(query: str) -> str:
    """保留检索词的内部边界和大小写，避免将不同请求当成同一次召回。"""
    return query.strip()

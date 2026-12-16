"""同一轮内的检索复用表：同一查询重跑只取一次证据，同一段正文只发一次。

与工具解耦放在单独模块：agent 的 Turn 持有它，工具只读写它，两边都不必互相依赖。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MemoEntry:
    """一次检索的可复用结果；shown_ids 用于重复调用时恢复去重标记。"""

    text: str
    hits: int
    shown_ids: tuple[int, ...] = ()


@dataclass
class RetrievalMemo:
    """同一轮内的检索复用与去重表。

    一轮里文档集合不变（上传、删除是分钟级动作），同一查询重跑只是白花一次
    embedding + ES + pgvector + rerank；不同查询命中同一段时，正文也只发一次。
    跨轮不缓存，文档增删立即生效。
    """

    # 键由工具名、文档范围与归一化查询组成；值含正文、命中条数与本次展示过的切片
    results: dict[tuple[str, ...], MemoEntry] = field(default_factory=dict)
    # 已发给模型的切片 id：不同查询命中同一段时只保留第一次的正文
    shown_hits: set[int] = field(default_factory=set)

    def reuse(self, key: tuple[str, ...]) -> MemoEntry | None:
        return self.results.get(key)

    def remember(
        self, key: tuple[str, ...], text: str, hits: int, shown_ids: set[int] | None = None
    ) -> None:
        self.results.setdefault(key, MemoEntry(text, hits, tuple(shown_ids or ())))


def reused(cached: MemoEntry) -> tuple[str, str]:
    """重复调用直接返回上次结果：模型要的是证据，不是再等一次检索。"""
    note = "这次调用与之前完全相同，结果没有变化，已省略重复检索；换检索词或换文档才能拿到新证据"
    return f"{cached.text}\n\n（{note}）", f"重复调用，复用上次 {cached.hits} 段"

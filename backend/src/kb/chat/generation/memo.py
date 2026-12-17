"""同一轮内的检索复用表：同一查询重跑只取一次证据，同一段正文只发一次。

与工具解耦放在单独模块：agent 的 Turn 持有它，工具只读写它，两边都不必互相依赖。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RetrievalMemo:
    """同一轮内的检索复用与去重表。

    一轮里文档集合不变（上传、删除是分钟级动作），同一查询重跑只是白花一次
    embedding + ES + pgvector + rerank；不同查询命中同一段时，正文也只发一次。
    跨轮不缓存，文档增删立即生效。
    """

    # 证据正文已经在消息列表里，复用表只需记录命中数。
    results: dict[tuple[str, ...], int] = field(default_factory=dict)
    # 已发给模型的切片 id：不同查询命中同一段时只保留第一次的正文
    shown_hits: set[int] = field(default_factory=set)

    def reuse(self, key: tuple[str, ...]) -> int | None:
        """None 表示还未完成该查询，零是可复用的空结果。"""
        return self.results.get(key)

    def remember(self, key: tuple[str, ...], hits: int) -> None:
        """同一查询在当前回答内沿用首次完成的结果。"""
        self.results.setdefault(key, hits)


def reuse_notice(hits: int) -> tuple[str, str]:
    """复用已在上下文里的结果，避免再发送一遍正文。"""
    previous = "沿用前面已给出的证据" if hits else "上次没有可用证据"
    return (
        f"同一查询已执行，{previous}。需要补查时请换检索词或文档。",
        f"重复调用，上次命中 {hits} 段",
    )

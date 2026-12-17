"""RRF 融合、重排与证据挑选：把多路召回收敛成少量切片。"""

from __future__ import annotations

import asyncio
import logging

from kb import providers
from kb.common.config import settings
from kb.retrieval.types import Hit

log = logging.getLogger(__name__)


async def rerank(query: str, candidates: list[Hit]) -> tuple[list[Hit], str, bool]:
    """重排有超时和分数底线；失败时保留 RRF 顺序并返回成功标记。"""
    try:
        reranked = await asyncio.wait_for(
            providers.rerank(query, [hit.text for hit in candidates], settings.rerank_top_n),
            timeout=settings.rerank_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 外部服务失败必须降级
        log.warning("rerank 不可用，回退 RRF：%s", exc)
        return candidates, "rerank 超时或失败，已回退 RRF", False

    hits: list[Hit] = []
    for index, score in reranked:
        hit = candidates[index]
        hit.score = score
        if score >= settings.rerank_score_floor:
            hits.append(hit)
    return hits, "", True


def fuse(keyword_hits: list[Hit], vector_hits: list[Hit]) -> list[Hit]:
    """RRF 只看排名，不比较两边分数量纲。"""
    scores: dict[int, float] = {}
    for ranked in (keyword_hits, vector_hits):
        for rank, hit in enumerate(ranked):
            scores[hit.id] = scores.get(hit.id, 0.0) + 1.0 / (settings.rrf_k + rank)
    by_id = {hit.id: hit for hit in keyword_hits + vector_hits}
    ordered = sorted(scores, key=lambda chunk_id: -scores[chunk_id])
    fused = [by_id[chunk_id] for chunk_id in ordered]
    for rank, hit in enumerate(fused):
        hit.score = 1.0 / (settings.rrf_k + rank)
    return fused


def diversify(hits: list[Hit], limit: int) -> list[Hit]:
    """同一文档最多留几条，避免一份简历占满所有证据位。

    上限是软上限：按上限挑不满 limit 时，用剩余命中按原顺序补齐。
    只有一篇文档相关时（读整本书、读一份合同），硬上限会把证据位空着，
    把 rerank 排名靠后的关键片段（例如事件结局）挡在外面。
    """
    chosen: set[int] = set()
    per_doc: dict[str, int] = {}
    for index, hit in enumerate(hits):
        if len(chosen) >= limit:
            break
        used = per_doc.get(hit.doc_id, 0)
        if used >= settings.retrieval_max_per_doc:
            continue
        chosen.add(index)
        per_doc[hit.doc_id] = used + 1
    # 第一轮没选满说明相关文档不够多：再按原顺序补，保持 rerank 的相对次序
    for index in range(len(hits)):
        if len(chosen) >= limit:
            break
        chosen.add(index)
    return [hit for index, hit in enumerate(hits) if index in chosen]


def summary(hits: list[Hit], note: str, fallback: str) -> str:
    """命中条数与降级说明合成一句给用户看的话。"""
    text = f"命中 {len(hits)} 段（{note}）"
    return f"{text}；{fallback}" if fallback else text

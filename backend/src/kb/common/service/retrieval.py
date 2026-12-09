"""混合检索：pg_bigm 关键词 ∥ 向量 → RRF 与向量并集；rerank 只在大候选集兜底。"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

import asyncpg

from kb.common.config import settings
from kb.common.db import Conn, get_pool
from kb.common.service import providers

log = logging.getLogger(__name__)

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")

KEYWORD_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text,
       bigm_similarity(c.text, $1) AS similarity
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE d.status = 'ready'
  AND ($2::uuid[] IS NULL OR c.doc_id = ANY($2::uuid[]))
  AND c.text LIKE ANY($3::text[])
ORDER BY bigm_similarity(c.text, $1) DESC
LIMIT $4
"""

VECTOR_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text,
       1 - (c.embedding <=> $1::halfvec) AS similarity
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.embedding IS NOT NULL
  AND d.status = 'ready'
  AND ($2::uuid[] IS NULL OR c.doc_id = ANY($2::uuid[]))
ORDER BY c.embedding <=> $1::halfvec
LIMIT $3
"""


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
    # 向量命中是余弦相似度，关键词命中是 bigm_similarity；两者量纲不同，
    # 只有向量命中参与 retrieval_min_similarity 过滤
    similarity: float = 0.0


@dataclass
class SearchOutcome:
    """一次检索的结果与可展示的降级说明。"""

    hits: list[Hit]
    summary: str


def kw_patterns(query: str) -> list[str]:
    """用 2-gram 构造 LIKE 模式：中文无需分词，编号/型号也不会被切错。"""
    patterns: list[str] = []
    for run in _CJK.findall(query):
        if len(run) == 1:
            patterns.append(run)
        patterns.extend(run[i : i + 2] for i in range(len(run) - 1))
    patterns.extend(word for word in _WORD.findall(query) if len(word) >= 2)
    return _unique_patterns(patterns)


def _unique_patterns(patterns: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for pattern in patterns:
        if pattern not in seen:
            seen.add(pattern)
            unique.append(f"%{_escape_like(pattern)}%")
    return unique[:32]


def _escape_like(value: str) -> str:
    """用户输入里的 % 和 _ 是 LIKE 通配符，必须转义成普通字符。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def keyword_search(
    conn: Conn, query: str, doc_ids: list[str] | None, limit: int
) -> list[Hit]:
    """关键词召回；无可用 2-gram 时返回空。"""
    patterns = kw_patterns(query)
    if not patterns:
        return []
    rows = await conn.fetch(KEYWORD_SQL, query, doc_ids, patterns, limit)
    return [_hit(row) for row in rows]


async def vector_search(
    conn: Conn, vec: list[float], doc_ids: list[str] | None, limit: int
) -> list[Hit]:
    """向量召回；过滤条件会削弱 HNSW，需放开迭代扫描。"""
    literal = "[" + ",".join(f"{value:.6f}" for value in vec) + "]"
    async with conn.transaction():
        await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        rows = await conn.fetch(VECTOR_SQL, literal, doc_ids, limit)
    return [_hit(row) for row in rows]


async def embed_query(query: str) -> list[float] | None:
    """取 query 向量；失败返回 None，让检索降级为关键词而不是整体失败。"""
    try:
        return (await providers.embed([query], "query"))[0]
    except Exception as exc:  # noqa: BLE001 - embedding 是增强项，失败要能降级
        log.warning("query embedding 不可用，检索降级为关键词：%s", exc)
        return None


async def search_knowledge(
    query: str,
    doc_ids: list[str] | None = None,
    *,
    query_vector: list[float] | None = None,
    reuse_vector: bool = False,
    limit: int | None = None,
) -> SearchOutcome:
    """关键词与向量并行召回，按 RRF + 向量并集选证据；候选多时才 rerank。"""
    pool = await get_pool()
    context_limit = max(1, limit or settings.retrieval_context_k)
    vector = query_vector
    if vector is None and not reuse_vector:
        vector = await embed_query(query)
    keyword_hits, vector_hits, fallback = await _recall(pool, query, vector, doc_ids)
    # 关键词命中的 bigm 分数与余弦不可比（实测长切片只有 0.05 上下），
    # 若按向量门槛统一过滤，等于把关键词这一路丢掉
    if vector is not None:
        vector_hits = [
            hit for hit in vector_hits if hit.similarity >= settings.retrieval_min_similarity
        ]
    candidates = _fuse(keyword_hits, vector_hits)
    if not candidates:
        empty = "证据相关性不足" if vector is not None and not keyword_hits else "没有命中"
        return SearchOutcome([], fallback or empty)

    reranked = False
    if len(candidates) >= settings.rerank_min_candidates:
        candidates, rerank_note = await _rerank(query, candidates[: settings.rerank_top_n])
        reranked = True
        fallback = rerank_note or fallback

    selected = (
        candidates[:context_limit] if reranked else _union(candidates, vector_hits)[:context_limit]
    )
    selected = _diversify(selected, context_limit)
    if not selected:
        return SearchOutcome([], "证据相关性不足")
    note = "rerank" if reranked else "本地融合"
    summary = f"命中 {len(selected)} 段（{note}）"
    if fallback:
        summary += f"；{fallback}"
    return SearchOutcome(selected, summary)


async def _recall(
    pool: asyncpg.Pool,
    query: str,
    vector: list[float] | None,
    doc_ids: list[str] | None,
) -> tuple[list[Hit], list[Hit], str]:
    """并行跑关键词和向量召回；任一路失败只丢这一路。"""
    async with pool.acquire() as first, pool.acquire() as second:
        calls = [keyword_search(first, query, doc_ids, settings.keyword_top_k)]
        if vector is not None:
            calls.append(vector_search(second, vector, doc_ids, settings.embed_top_k))
        results = await asyncio.gather(*calls, return_exceptions=True)

    keyword_hits = results[0] if isinstance(results[0], list) else []
    vector_hits = results[1] if len(results) > 1 and isinstance(results[1], list) else []
    fallback = ""
    if not isinstance(results[0], list):
        log.warning("关键词召回失败：%s", results[0])
        fallback = "关键词不可用"
    if vector is None:
        fallback = "向量不可用，已降级为关键词"
    elif len(results) > 1 and not isinstance(results[1], list):
        log.warning("向量召回失败：%s", results[1])
        fallback = "向量不可用，已降级为关键词"
    return keyword_hits, vector_hits, fallback


async def _rerank(query: str, candidates: list[Hit]) -> tuple[list[Hit], str]:
    """rerank 有超时和分数底线；失败时保留 RRF 顺序。"""
    try:
        reranked = await asyncio.wait_for(
            providers.rerank(query, [hit.text for hit in candidates], settings.rerank_top_n),
            timeout=settings.rerank_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 外部服务失败必须降级
        log.warning("rerank 不可用，回退 RRF：%s", exc)
        return candidates, "rerank 超时或失败，已回退 RRF"

    hits: list[Hit] = []
    for index, score in reranked:
        hit = candidates[index]
        hit.score = score
        if score >= settings.rerank_score_floor:
            hits.append(hit)
    return hits, ""


def _fuse(keyword_hits: list[Hit], vector_hits: list[Hit]) -> list[Hit]:
    """RRF 只看排名，不比较两边分数量纲。"""
    scores: dict[int, float] = {}
    for ranked in (keyword_hits, vector_hits):
        for rank, hit in enumerate(ranked):
            scores[hit.id] = scores.get(hit.id, 0.0) + 1.0 / (60 + rank)
    by_id = {hit.id: hit for hit in keyword_hits + vector_hits}
    ordered = sorted(scores, key=lambda chunk_id: -scores[chunk_id])
    fused = [by_id[chunk_id] for chunk_id in ordered]
    for rank, hit in enumerate(fused):
        hit.score = 1.0 / (60 + rank)
    return fused


def _union(fused: list[Hit], vector_hits: list[Hit]) -> list[Hit]:
    """RRF 前几条 + 向量前几条：补上词面不匹配但语义命中的切片。"""
    out: list[Hit] = []
    seen: set[int] = set()
    for hit in fused[: settings.retrieval_union_k] + vector_hits[: settings.retrieval_union_k]:
        if hit.id in seen:
            continue
        seen.add(hit.id)
        out.append(hit)
    return out


def _diversify(hits: list[Hit], limit: int) -> list[Hit]:
    """同一文档最多留几条，避免一份简历占满所有证据位。"""
    out: list[Hit] = []
    per_doc: dict[str, int] = {}
    for hit in hits:
        used = per_doc.get(hit.doc_id, 0)
        if used >= settings.retrieval_max_per_doc:
            continue
        out.append(hit)
        per_doc[hit.doc_id] = used + 1
        if len(out) >= limit:
            break
    return out


def _hit(row: asyncpg.Record) -> Hit:
    return Hit(
        id=row["id"],
        doc_id=str(row["doc_id"]),
        doc_name=row["doc_name"],
        page=row["page"],
        heading_path=row["heading_path"],
        text=row["text"],
        parent_text=row["parent_text"],
        score=0.0,
        similarity=float(row.get("similarity") or 0.0),
    )

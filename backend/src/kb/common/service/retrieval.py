"""混合检索：pg_bigm 关键词 ∥ 向量 → RRF → rerank。"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import asyncpg

from kb.common.config import settings
from kb.common.db import get_pool
from kb.common.service import providers

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")

KEYWORD_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.embedding IS NOT NULL
  AND d.status = 'ready'
  AND ($2::uuid[] IS NULL OR c.doc_id = ANY($2::uuid[]))
  AND c.text LIKE ANY($3::text[])
ORDER BY bigm_similarity(c.text, $1) DESC
LIMIT $4
"""

VECTOR_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text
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
    conn: asyncpg.Connection, query: str, doc_ids: list[str] | None, limit: int
) -> list[Hit]:
    """关键词召回；无可用 2-gram 时返回空。"""
    patterns = kw_patterns(query)
    if not patterns:
        return []
    rows = await conn.fetch(KEYWORD_SQL, query, doc_ids, patterns, limit)
    return [_hit(row) for row in rows]


async def vector_search(
    conn: asyncpg.Connection, vec: list[float], doc_ids: list[str] | None, limit: int
) -> list[Hit]:
    """向量召回；过滤条件会削弱 HNSW，需放开迭代扫描。"""
    literal = "[" + ",".join(f"{value:.6f}" for value in vec) + "]"
    async with conn.transaction():
        await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        rows = await conn.fetch(VECTOR_SQL, literal, doc_ids, limit)
    return [_hit(row) for row in rows]


async def hybrid_search(query: str, doc_ids: list[str] | None = None) -> list[Hit]:
    """关键词与向量并行召回，RRF 融合后用 rerank 重排。"""
    pool = await get_pool()
    query_vec = (await providers.embed([query], "query"))[0]
    async with pool.acquire() as first, pool.acquire() as second:
        keyword_hits, vector_hits = await asyncio.gather(
            keyword_search(first, query, doc_ids, settings.keyword_top_k),
            vector_search(second, query_vec, doc_ids, settings.embed_top_k),
        )
    candidates = _fuse(keyword_hits, vector_hits)
    if not candidates:
        return []
    reranked = await providers.rerank(
        query, [hit.text for hit in candidates], settings.rerank_top_n
    )
    return _apply_rerank(candidates, reranked)


def _fuse(keyword_hits: list[Hit], vector_hits: list[Hit]) -> list[Hit]:
    """RRF 只看排名，不比较两边分数量纲。"""
    scores: dict[int, float] = {}
    for ranked in (keyword_hits, vector_hits):
        for rank, hit in enumerate(ranked):
            scores[hit.id] = scores.get(hit.id, 0.0) + 1.0 / (60 + rank)
    by_id = {hit.id: hit for hit in keyword_hits + vector_hits}
    ordered = sorted(scores, key=lambda chunk_id: -scores[chunk_id])
    return [by_id[chunk_id] for chunk_id in ordered[: settings.rerank_top_n]]


def _apply_rerank(candidates: list[Hit], reranked: list[tuple[int, float]]) -> list[Hit]:
    hits: list[Hit] = []
    for index, score in reranked:
        hit = candidates[index]
        hit.score = score
        hits.append(hit)
    return hits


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
    )


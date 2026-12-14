"""混合检索：ES BM25 ∥ pgvector 向量 → RRF 与向量并集 → rerank 精度层。"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kb import providers
from kb.common import observability
from kb.common.config import settings
from kb.common.db import get_engine
from kb.retrieval import es_index
from kb.retrieval.fusion import fuse, rerank, select_hits, summary
from kb.retrieval.types import Hit, SearchOutcome, SearchResults

log = logging.getLogger(__name__)

# ES 只存正文，parent_text 与状态仍在 PG：命中后按 id 回表，一次查询补齐。
# 文档范围拆成两条 SQL：`(参数 IS NULL OR ...)` 在通用计划下让 doc_id 不可索引化，
# 也拿不到选择性估算；两条各自成计划，值仍全部走绑定参数。
HYDRATE_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text, c.ord
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.id = ANY(CAST(:ids AS bigint[]))
  AND d.status = 'ready'
  AND length(c.text) >= :min_chars
"""

HYDRATE_SQL_BY_DOCS = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text, c.ord
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.id = ANY(CAST(:ids AS bigint[]))
  AND d.status = 'ready'
  AND c.doc_id = ANY(CAST(:doc_ids AS uuid[]))
  AND length(c.text) >= :min_chars
"""

VECTOR_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text, c.ord,
       1 - (c.embedding <=> CAST(:vec AS halfvec)) AS similarity
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.embedding IS NOT NULL
  AND d.status = 'ready'
  AND length(c.text) >= :min_chars
ORDER BY c.embedding <=> CAST(:vec AS halfvec)
LIMIT :limit
"""

VECTOR_SQL_BY_DOCS = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text, c.ord,
       1 - (c.embedding <=> CAST(:vec AS halfvec)) AS similarity
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.embedding IS NOT NULL
  AND d.status = 'ready'
  AND c.doc_id = ANY(CAST(:doc_ids AS uuid[]))
  AND length(c.text) >= :min_chars
ORDER BY c.embedding <=> CAST(:vec AS halfvec)
LIMIT :limit
"""

# 收尾类问题：叙事文本的结局通常不再重复主角名字，词面与语义都会把它排到后面；
# 命中后按原文顺序补读一段，保证模型至少看到紧接事件之后的文本。
_ENDING_QUERY = re.compile(
    r"最后|最後|结局|結局|最终|最終|收场|收場|后来|後來|之后|之後|以后|以後|后续|後續|下文|下场|下場|结果|結果"
)
# 只对 rerank 最靠前的几个命中取后文：窗口必须建立在真正相关的事件位置上，
# 否则会把无关章节的后续也带进来。
FOLLOW_UP_ANCHORS = 3
FOLLOW_UP_MAX_DOCS = 2

FOLLOW_UP_SQL = """
SELECT c.id, c.doc_id, d.name AS doc_name, c.page, c.heading_path, c.text, c.parent_text, c.ord
FROM chunks c JOIN documents d ON d.id = c.doc_id
WHERE c.doc_id = CAST(:doc_id AS uuid)
  AND d.status = 'ready'
  AND length(c.text) >= :min_chars
  AND c.ord > :lo
  AND c.ord <= :hi
ORDER BY c.ord
"""


def _doc_scoped_sql(
    doc_ids: list[str] | None, plain: str, scoped: str
) -> tuple[str, dict[str, object]]:
    """没限定文档时用不带过滤的 SQL；显式空列表由调用方提前返回。"""
    if doc_ids is None:
        return plain, {}
    return scoped, {"doc_ids": doc_ids}


async def keyword_search(
    conn: AsyncConnection, query: str, doc_ids: list[str] | None, limit: int
) -> list[Hit]:
    """ES BM25 召回后回 PG 取正文，保持 ES 的排序。"""
    return await hydrate_hits(conn, await es_index.search(query, doc_ids, limit), doc_ids)


async def hydrate_hits(
    conn: AsyncConnection, matches: list[tuple[int, float]], doc_ids: list[str] | None
) -> list[Hit]:
    """按 ES 的命中顺序回表补正文；ES 里残留的失效切片直接丢弃。"""
    if not matches or (doc_ids is not None and not doc_ids):
        return []
    sql, extra = _doc_scoped_sql(doc_ids, HYDRATE_SQL, HYDRATE_SQL_BY_DOCS)
    result = await conn.execute(
        text(sql),
        {
            "ids": [chunk_id for chunk_id, _ in matches],
            "min_chars": settings.min_retrieval_chars,
            **extra,
        },
    )
    by_id = {row.id: row for row in result.fetchall()}
    return [_hit(by_id[chunk_id], score) for chunk_id, score in matches if chunk_id in by_id]


async def vector_search(
    conn: AsyncConnection, vec: list[float], doc_ids: list[str] | None, limit: int
) -> list[Hit]:
    """向量召回；过滤条件会削弱 HNSW，需放开迭代扫描。"""
    if doc_ids is not None and not doc_ids:
        return []
    sql, extra = _doc_scoped_sql(doc_ids, VECTOR_SQL, VECTOR_SQL_BY_DOCS)
    literal = "[" + ",".join(f"{value:.6f}" for value in vec) + "]"
    async with conn.begin():
        await conn.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        rows = (
            await conn.execute(
                text(sql),
                {
                    "vec": literal,
                    "limit": limit,
                    "min_chars": settings.min_retrieval_chars,
                    **extra,
                },
            )
        ).fetchall()
    return [_hit(row, float(row.similarity)) for row in rows]


async def embed_query(query: str) -> list[float] | None:
    """取 query 向量；失败返回 None，让检索降级为关键词而不是整体失败。"""
    try:
        return await providers.embed_query(query)
    except Exception as exc:  # noqa: BLE001 - embedding 是增强项，失败要能降级
        log.warning("query embedding 不可用，检索降级为关键词：%s", exc)
        return None


@observability.observed("retrieval.search", capture_input=False)
async def search_knowledge(
    query: str,
    doc_ids: list[str] | None = None,
    *,
    query_vector: list[float] | None = None,
    reuse_vector: bool = False,
    limit: int | None = None,
    union_k: int | None = None,
    follow_up: bool = False,
) -> SearchOutcome:
    """关键词与向量并行召回，按 RRF 融合后重排；候选多于最终条数就 rerank。

    union_k 是并集每路取的条数：问答沿用默认配置，检索页传 limit 才能拿满一页。
    follow_up 只给问答侧开：收尾类问题会按命中位置补读后文，检索页不需要。
    """
    observability.set_input({"query": query, "doc_ids": doc_ids, "limit": limit})
    engine = await get_engine()
    context_limit = max(1, limit or settings.retrieval_context_k)
    vector = query_vector
    if vector is None and not reuse_vector:
        vector = await embed_query(query)
    keyword_hits, vector_hits, fallback = await _recall(engine, query, vector, doc_ids)
    # 关键词命中是 BM25 分数，与余弦量纲不同；只有向量参与 cosine 门槛，
    # 否则关键词这一路会被整体丢掉
    if vector is not None:
        vector_hits = [
            hit for hit in vector_hits if hit.similarity >= settings.retrieval_min_similarity
        ]
    candidates = fuse(keyword_hits, vector_hits)
    if not candidates:
        empty = "证据相关性不足" if vector is not None and not keyword_hits else "没有命中"
        return SearchOutcome([], fallback or empty)

    reranked = False
    rerank_ok = False
    if len(candidates) >= settings.rerank_min_candidates:
        candidates, rerank_note, rerank_ok = await rerank(
            query, candidates[: settings.rerank_top_n]
        )
        reranked = True
        fallback = rerank_note or fallback

    union_size = max(1, union_k or settings.retrieval_union_k)
    selected = select_hits(candidates, vector_hits, context_limit, union_size, reranked=reranked)
    if not selected:
        return SearchOutcome([], "证据相关性不足")
    note = "rerank" if rerank_ok else "本地融合"
    if follow_up and _ENDING_QUERY.search(query):
        selected, added = await _append_follow_up(engine, selected, context_limit)
        if added:
            note += f"，补读后文 {added} 段"
    return SearchOutcome(selected, summary(selected, note, fallback), reranked=reranked)


async def _append_follow_up(
    engine: AsyncEngine, hits: list[Hit], limit: int
) -> tuple[list[Hit], int]:
    """收尾类问题按原文顺序补读命中位置之后的一段。

    只给少数文档的问答补：多文档时“结局”可能指不同对象，逐篇补读会把证据位撑爆。
    每篇文档最多补一条，总条数不超过 limit + 1，避免挤掉已有证据和超上下文预算。
    """
    doc_ids = {hit.doc_id for hit in hits}
    if not doc_ids or len(doc_ids) > FOLLOW_UP_MAX_DOCS:
        return hits, 0
    windows = _follow_up_windows(hits)
    if not windows:
        return hits, 0
    seen = {hit.id for hit in hits}
    extra: list[Hit] = []
    budget = min(max(1, limit + 1 - len(hits)), FOLLOW_UP_MAX_DOCS)
    for doc_id, spans in windows.items():
        if len(extra) >= budget:
            break
        hit = await _follow_up_hit(engine, doc_id, spans, seen)
        if hit is None:
            continue
        extra.append(hit)
        seen.add(hit.id)
    return hits + extra, len(extra)


def _follow_up_windows(hits: list[Hit]) -> dict[str, list[tuple[int, int]]]:
    """取 rerank 最靠前几条命中的后文窗口，按文档分组。"""
    windows: dict[str, list[tuple[int, int]]] = {}
    for hit in hits[:FOLLOW_UP_ANCHORS]:
        if hit.ord <= 0:
            continue
        windows.setdefault(hit.doc_id, []).append(
            (hit.ord, hit.ord + settings.retrieval_follow_up_span)
        )
    return windows


async def _follow_up_hit(
    engine: AsyncEngine, doc_id: str, spans: list[tuple[int, int]], seen: set[int]
) -> Hit | None:
    """读一篇文档窗口内最靠后、且尚未入选的切片；失败降级为不补。"""
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(FOLLOW_UP_SQL),
                    {
                        "doc_id": doc_id,
                        "min_chars": settings.min_retrieval_chars,
                        "lo": min(start for start, _ in spans),
                        "hi": max(end for _, end in spans),
                    },
                )
            ).fetchall()
    except Exception as exc:  # noqa: BLE001 - 补读是增强项，失败不能拖垮本轮检索
        log.warning("后文补读失败：%s", exc)
        return None
    picked = _pick_follow_up(rows, spans, seen)
    return _hit(picked) if picked is not None else None


def _pick_follow_up(
    rows: Sequence[Row], spans: list[tuple[int, int]], seen: set[int]
) -> Row | None:
    """取窗口内最靠后的一块：问“结局”时，时间线越靠后越接近收尾。"""
    candidates = [
        row
        for row in rows
        if row.id not in seen and any(start < row.ord <= end for start, end in spans)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: row.ord)


async def search_for_display(query: str, limit: int) -> SearchResults:
    """检索页复用同一召回链路，并补上前端高亮用的查询词。"""
    outcome, terms = await asyncio.gather(
        search_knowledge(query, limit=limit, union_k=limit), query_terms(query)
    )
    return SearchResults(outcome.hits, outcome.summary, terms, outcome.reranked)


async def query_terms(query: str) -> list[str]:
    """取用于高亮的查询词；ES 分词不可用时退回按空白与标点切分。"""
    terms = await es_index.analyze_query(query)
    if terms:
        # 单字词命中率高但噪音大，只保留查询本身就是单字的情况
        stripped = query.strip()
        kept = [term for term in terms if len(term) > 1 or term == stripped]
        if kept:
            return kept
    return _split_terms(query)


_TERM_SPLIT = re.compile(r"[\s\W_]+", re.UNICODE)


def _split_terms(query: str) -> list[str]:
    """ES 不可用时的兜底切词：按空白与标点分段，中文整段保留。"""
    return [part for part in _TERM_SPLIT.split(query) if part]


async def _recall(
    engine: AsyncEngine,
    query: str,
    vector: list[float] | None,
    doc_ids: list[str] | None,
) -> tuple[list[Hit], list[Hit], str]:
    """并行跑关键词和向量召回；任一路失败只丢这一路。

    ES 是 HTTP 请求，先发出去再取连接：等 ES 期间不占着池里的连接，
    向量召回与回表各自短取一条，任何时刻峰值只有一条。
    """
    keyword_task = asyncio.create_task(es_index.search(query, doc_ids, settings.keyword_top_k))
    try:
        vector_hits, vector_error = await _recall_vector(engine, vector, doc_ids)
        keyword_hits, keyword_error = await _recall_keyword(engine, keyword_task, doc_ids)
    finally:
        # 取连接失败、调用方被取消等提前退出的路径上，别留下没人消费的 ES 请求
        keyword_task.cancel()
        await asyncio.gather(keyword_task, return_exceptions=True)

    fallback = ""
    if keyword_error is not None:
        log.warning("关键词召回失败：%s", keyword_error)
        fallback = "关键词不可用"
    if vector is None:
        fallback = "向量不可用，已降级为关键词"
    elif vector_error is not None:
        log.warning("向量召回失败：%s", vector_error)
        fallback = "向量不可用，已降级为关键词"
    return keyword_hits, vector_hits, fallback


async def _recall_vector(
    engine: AsyncEngine, vector: list[float] | None, doc_ids: list[str] | None
) -> tuple[list[Hit], Exception | None]:
    """向量召回；失败只记下原因，让关键词这一路继续。"""
    if vector is None:
        return [], None
    try:
        async with engine.connect() as conn:
            return await vector_search(conn, vector, doc_ids, settings.embed_top_k), None
    except Exception as exc:  # noqa: BLE001 - 单路失败降级，不整体报错
        return [], exc


async def _recall_keyword(
    engine: AsyncEngine,
    task: asyncio.Task[list[tuple[int, float]]],
    doc_ids: list[str] | None,
) -> tuple[list[Hit], Exception | None]:
    """等 ES 结果（此时不占连接），拿到后再短取一条连接回表。"""
    try:
        matches = await task
    except Exception as exc:  # noqa: BLE001 - 单路失败降级，不整体报错
        return [], exc
    if not matches:
        return [], None
    try:
        async with engine.connect() as conn:
            return await hydrate_hits(conn, matches, doc_ids), None
    except Exception as exc:  # noqa: BLE001 - 单路失败降级，不整体报错
        return [], exc


def _hit(row: Row, similarity: float = 0.0) -> Hit:
    return Hit(
        id=row.id,
        doc_id=str(row.doc_id),
        doc_name=row.doc_name,
        page=row.page,
        heading_path=row.heading_path,
        text=row.text,
        parent_text=row.parent_text,
        score=0.0,
        similarity=similarity,
        ord=int(row.ord),
    )

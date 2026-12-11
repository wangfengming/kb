"""切片关键词索引：只存切片正文与 doc_id，检索返回 chunk_id 与 BM25 分数。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from kb import observability
from kb.common import es
from kb.common.config import settings
from kb.common.db import get_conn
from kb.documents.models import Chunk, Document

log = logging.getLogger(__name__)

INDEX_BODY: dict = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            # keyword 才能做“只在这几篇里问”的精确过滤
            "doc_id": {"type": "keyword"},
            # 文档版本号：覆盖入库时用它区分新旧条目
            "version": {"type": "long"},
            # 建索引用 ik_max_word 提高召回，查询用 ik_smart 避免切得过碎
            "text": {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"},
        }
    },
}


async def ensure_index() -> None:
    """等 ES 就绪、建索引，再按 PG 对账；两切片数不一致时全量重建。"""
    client = await es.get_client()
    await es.wait_ready(client)
    await es.ensure_index(client, settings.es_index, INDEX_BODY)
    async with get_conn() as conn:
        # 事务级锁：随连接的事务结束自动释放。会话级锁在协程被取消时
        # 可能漏掉 unlock，把锁带回池里的连接上，之后一直跳过对账
        locked = await conn.scalar(select(func.pg_try_advisory_xact_lock(es.SYNC_LOCK_KEY)))
        if not locked:
            log.info("另一个进程正在对账 ES 索引，跳过")
            return
        await _rebuild_if_stale(conn)


async def index_document(doc_id: str, version: int, rows: list[tuple[int, str]]) -> None:
    """覆盖写入一篇文档的切片：先写新版本，再按版本清掉旧条目。

    先写后删的顺序保证并发的旧任务晚到时只留下自己的旧条目，不会删掉新版本的条目；
    旧条目回表时会被 status 过滤掉，下次对账重建时消失。
    """
    tagged = [(chunk_id, doc_id, text, version) for chunk_id, text in rows]
    for start in range(0, len(tagged), es.BULK_BATCH):
        await _bulk(tagged[start : start + es.BULK_BATCH])
    await _prune_older(doc_id, version)


async def _prune_older(doc_id: str, version: int) -> None:
    """删掉同一文档的低版本条目；索引不存在时视为已清空。"""
    query = {
        "bool": {
            "filter": [
                {"term": {"doc_id": doc_id}},
                {"range": {"version": {"lt": version}}},
            ]
        }
    }
    await es.delete_by_query(settings.es_index, query)


async def remove_document(doc_id: str) -> None:
    """删除文档后清理它的切片；索引不存在时视为已清空。"""
    await es.delete_by_query(settings.es_index, {"term": {"doc_id": doc_id}})


@observability.observed("es.search", as_type="retriever", capture_input=False)
async def search(query: str, doc_ids: list[str] | None, limit: int) -> list[tuple[int, float]]:
    """BM25 召回，返回 (chunk_id, 分数)，顺序即 ES 排序。"""
    observability.set_input({"query": query[:200], "doc_ids": doc_ids, "limit": limit})
    # 显式传空列表表示限定到零篇文档，结果必然为空；照常查会白扫一遍全库
    if doc_ids is not None and not doc_ids:
        return []
    client = await es.get_client()
    body = {
        "size": limit,
        "track_total_hits": False,
        "_source": False,
        "query": {
            "bool": {
                "must": [{"match": {"text": {"query": query}}}],
                "filter": [] if not doc_ids else [{"terms": {"doc_id": doc_ids}}],
            }
        },
    }
    resp = await es.request(client, "POST", f"/{settings.es_index}/_search", json=body)
    resp.raise_for_status()
    return [(int(hit["_id"]), float(hit["_score"])) for hit in resp.json()["hits"]["hits"]]


async def analyze_query(query: str) -> list[str]:
    """按索引的查询分词器切词，供前端高亮；ES 不可用时返回空列表由调用方降级。"""
    client = await es.get_client()
    try:
        resp = await es.request(
            client,
            "POST",
            f"/{settings.es_index}/_analyze",
            json={"field": "text", "text": query},
        )
        resp.raise_for_status()
        payload = resp.json()
        raw_tokens = payload.get("tokens", []) if isinstance(payload, dict) else []
        tokens = [
            str(token.get("token", "")).strip() for token in raw_tokens if isinstance(token, dict)
        ]
    except Exception as exc:  # noqa: BLE001 - 高亮是增强项，失败不能拖垮检索
        log.warning("查询分词不可用，高亮退回原词切分：%s", exc)
        return []
    return [token for token in dict.fromkeys(tokens) if token]


async def rebuild() -> None:
    """按 PG 全量重建：ES 是派生数据，删掉可直接从切片重放。"""
    client = await es.get_client()
    await client.delete(f"/{settings.es_index}", timeout=settings.es_write_timeout_s)
    resp = await client.put(
        f"/{settings.es_index}", json=INDEX_BODY, timeout=settings.es_write_timeout_s
    )
    resp.raise_for_status()
    total = 0
    async with get_conn() as conn:
        async for rows in _iter_ready_rows(conn):
            await _bulk(rows)
            total += len(rows)
    log.info("ES 索引重建完成：%s 个切片", total)


async def _rebuild_if_stale(conn: AsyncConnection) -> None:
    """ES 与 PG 的 ready 切片数不一致就重建；两边都按同一条件统计。"""
    client = await es.get_client()
    es_count = (await es.request(client, "POST", f"/{settings.es_index}/_count")).json()["count"]
    pg_count = await conn.scalar(
        select(func.count())
        .select_from(Chunk)
        .join(Document, Document.id == Chunk.doc_id)
        .where(Document.status == "ready")
    )
    if es_count == pg_count:
        return
    log.warning("ES 索引与 PG 不一致（ES %s / PG %s），按 PG 重建", es_count, pg_count)
    await rebuild()


async def _iter_ready_rows(conn: AsyncConnection) -> AsyncIterator[list[tuple[int, str, str, int]]]:
    """按 chunk id 键集翻页取 ready 切片，避免大 offset 与新数据错位。"""
    after = 0
    while True:
        rows = (
            await conn.execute(
                text(
                    """SELECT c.id, c.doc_id, c.text, d.version
                       FROM chunks c JOIN documents d ON d.id = c.doc_id
                       WHERE d.status = 'ready' AND c.id > :after
                       ORDER BY c.id LIMIT :limit"""
                ),
                {"after": after, "limit": es.BULK_BATCH},
            )
        ).fetchall()
        if not rows:
            return
        yield [(row.id, str(row.doc_id), row.text, row.version) for row in rows]
        after = rows[-1].id


async def _bulk(rows: list[tuple[int, str, str, int]]) -> None:
    """批量写入切片并等 refresh，保证入库完成后立刻可检索。"""
    docs = [
        (chunk_id, {"doc_id": doc_id, "text": chunk_text, "version": version})
        for chunk_id, doc_id, chunk_text, version in rows
    ]
    await es.bulk_docs(settings.es_index, docs)

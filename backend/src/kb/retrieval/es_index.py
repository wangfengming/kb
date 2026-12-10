"""ES 关键词索引：只存切片正文与 doc_id，检索返回 chunk_id 与 BM25 分数。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from kb.common.config import settings
from kb.common.db import get_conn

log = logging.getLogger(__name__)

# 重建时按批读 PG、写 ES，避免一次把全库切片堆进内存
SYNC_BATCH = 500
# API 与 worker 会同时启动；对账与重建用 advisory lock 串行化
SYNC_LOCK_KEY = 27492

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

_client: httpx.AsyncClient | None = None


async def _get_client() -> httpx.AsyncClient:
    """复用长连接客户端；默认超时按读路径给，写路径逐次覆盖成写超时。"""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=settings.elasticsearch_url.rstrip("/"),
            timeout=settings.es_search_timeout_s,
            # trust_env 默认会读 HTTP_PROXY/ALL_PROXY：本机设了代理时，ES 请求会被
            # 转发到代理，启动对账直接失败。ES 是本地/内网地址，不该走系统代理。
            trust_env=False,
        )
    return _client


async def close() -> None:
    """关闭连接客户端。"""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# ES 重启后池里可能留着已断的连接：换一条重发一次就成功。
# 只重试连接层错误；超时不重试，否则一轮问答的等待会翻倍。
_SEND_ATTEMPTS = 2


async def _request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """发一次 ES 请求；断连、协议错这类连接层失败换一条连接重试一次。

    只给幂等调用用：建索引（PUT /{index}）对已存在索引返回 400，重放会把
    成功变成失败，所以那条路径仍走裸 client 调用。
    """
    attempts = 0
    while True:
        attempts += 1
        try:
            return await client.request(method, url, **kwargs)
        except httpx.TimeoutException:
            raise
        except httpx.TransportError as exc:
            if attempts >= _SEND_ATTEMPTS:
                raise
            log.warning("ES %s %s 连接异常，换一条连接重试：%s", method, url, exc)


async def ensure_index() -> None:
    """等 ES 就绪、建索引，再按 PG 对账；两切片数不一致时全量重建。"""
    client = await _get_client()
    await _wait_ready(client)
    if (await _request(client, "HEAD", f"/{settings.es_index}")).status_code == 404:
        resp = await client.put(
            f"/{settings.es_index}", json=INDEX_BODY, timeout=settings.es_write_timeout_s
        )
        resp.raise_for_status()
        log.info("创建 ES 索引 %s", settings.es_index)
    async with get_conn() as conn:
        # 事务级锁：随连接的事务结束自动释放。会话级锁在协程被取消时
        # 可能漏掉 unlock，把锁带回池里的连接上，之后一直跳过对账
        locked = await conn.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": SYNC_LOCK_KEY}
        )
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
    for start in range(0, len(tagged), SYNC_BATCH):
        await _bulk(tagged[start : start + SYNC_BATCH])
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
    await _delete_by_query(query)


async def remove_document(doc_id: str) -> None:
    """删除文档后清理它的切片；索引不存在时视为已清空。"""
    await _delete_by_query({"term": {"doc_id": doc_id}})


async def _delete_by_query(query: dict) -> None:
    """按查询删文档并立即刷新；索引不存在时视为已清空。"""
    client = await _get_client()
    resp = await _request(
        client,
        "POST",
        f"/{settings.es_index}/_delete_by_query",
        params={"refresh": "true", "conflicts": "proceed"},
        json={"query": query},
        timeout=settings.es_write_timeout_s,
    )
    if resp.status_code != 404:
        resp.raise_for_status()


async def search(query: str, doc_ids: list[str] | None, limit: int) -> list[tuple[int, float]]:
    """BM25 召回，返回 (chunk_id, 分数)，顺序即 ES 排序。"""
    # 显式传空列表表示限定到零篇文档，结果必然为空；照常查会白扫一遍全库
    if doc_ids is not None and not doc_ids:
        return []
    client = await _get_client()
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
    resp = await _request(client, "POST", f"/{settings.es_index}/_search", json=body)
    resp.raise_for_status()
    return [(int(hit["_id"]), float(hit["_score"])) for hit in resp.json()["hits"]["hits"]]


async def rebuild() -> None:
    """按 PG 全量重建：ES 是派生数据，删掉可直接从切片重放。"""
    client = await _get_client()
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


async def _wait_ready(client: httpx.AsyncClient, window: float = 30.0) -> None:
    """ES 可能比 API 晚就绪（容器冷启动要加载词典），给一段重试窗口。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    last: Exception | None = None
    while True:
        try:
            if (await client.get("/")).status_code == 200:
                return
        except httpx.HTTPError as exc:
            last = exc
        else:
            last = RuntimeError("ES 未就绪")
        if loop.time() >= deadline:
            raise RuntimeError(f"ES 在 {window:.0f}s 内未就绪：{last}") from last
        await asyncio.sleep(1)


async def _rebuild_if_stale(conn: AsyncConnection) -> None:
    """ES 与 PG 的 ready 切片数不一致就重建；两边都按同一条件统计。"""
    client = await _get_client()
    es_count = (await _request(client, "POST", f"/{settings.es_index}/_count")).json()["count"]
    pg_count = await conn.scalar(
        text(
            """SELECT count(*) FROM chunks c JOIN documents d ON d.id = c.doc_id
               WHERE d.status = 'ready'"""
        )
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
                {"after": after, "limit": SYNC_BATCH},
            )
        ).fetchall()
        if not rows:
            return
        yield [(row.id, str(row.doc_id), row.text, row.version) for row in rows]
        after = rows[-1].id


async def _bulk(rows: list[tuple[int, str, str, int]]) -> None:
    """批量写入并等 refresh，保证入库完成后立刻可检索。"""
    if not rows:
        return
    client = await _get_client()
    lines: list[str] = []
    for chunk_id, doc_id, chunk_text, version in rows:
        lines.append(json.dumps({"index": {"_id": chunk_id}}))
        lines.append(json.dumps({"doc_id": doc_id, "text": chunk_text, "version": version}))
    resp = await _request(
        client,
        "POST",
        f"/{settings.es_index}/_bulk",
        params={"refresh": "wait_for"},
        content=("\n".join(lines) + "\n").encode(),
        headers={"Content-Type": "application/x-ndjson"},
        timeout=settings.es_write_timeout_s,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("errors"):
        # bulk 的每条结果是 {"index": {...}}，error 嵌在动作名下
        failed = sum(
            1 for item in payload["items"] if any(result.get("error") for result in item.values())
        )
        raise RuntimeError(f"ES 批量写入失败 {failed} 条（共 {len(rows)} 条）")

"""会话标题的 ES 索引：标题检索、写路径与启动对账；ES 是 PG 的派生数据。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from kb.common import es
from kb.common.config import settings
from kb.common.db import get_conn

log = logging.getLogger(__name__)

# 标题很短，用与切片同一套分词口径，避免同一句话在两边切法不同
INDEX_BODY: dict = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            "title": {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"},
        }
    },
}

# uuid 排序的起点；会话 id 都是 uuid4，用零值做键集游标不会漏数据
_NIL_UUID = "00000000-0000-0000-0000-000000000000"


async def ensure_index() -> None:
    """等 ES 就绪、建索引，再与 PG 对账。"""
    client = await es.get_client()
    await es.wait_ready(client)
    await es.ensure_index(client, settings.es_conversation_index, INDEX_BODY)
    async with get_conn() as conn:
        locked = await conn.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": es.SYNC_LOCK_KEY}
        )
        if not locked:
            log.info("另一个进程正在对账 ES 索引，跳过会话标题")
            return
        await _sync_titles(conn)


async def search_titles(query: str, limit: int) -> list[str]:
    """标题 BM25 检索，返回按相关性排序的会话 id。"""
    client = await es.get_client()
    body = {
        "size": limit,
        "track_total_hits": False,
        "_source": False,
        "query": {"match": {"title": {"query": query}}},
    }
    resp = await es.request(client, "POST", f"/{settings.es_conversation_index}/_search", json=body)
    resp.raise_for_status()
    return [hit["_id"] for hit in resp.json()["hits"]["hits"]]


async def index_title(conv_id: str, title: str, *, create_only: bool = False) -> None:
    """写一条会话标题并等 refresh，改完立刻能搜到。

    create_only 用于建会话：标题已存在说明改名先落到了 ES，旧标题不能覆盖回去。
    """
    client = await es.get_client()
    params = {"refresh": "wait_for"}
    if create_only:
        params["op_type"] = "create"
    resp = await es.request(
        client,
        "PUT",
        f"/{settings.es_conversation_index}/_doc/{conv_id}",
        params=params,
        json={"title": title},
        timeout=settings.es_write_timeout_s,
    )
    if create_only and resp.status_code == 409:
        return
    resp.raise_for_status()


async def remove_title(conv_id: str) -> None:
    """删除会话标题；索引或文档不存在都视为已清理。"""
    client = await es.get_client()
    resp = await es.request(
        client,
        "DELETE",
        f"/{settings.es_conversation_index}/_doc/{conv_id}",
        params={"refresh": "wait_for"},
        timeout=settings.es_write_timeout_s,
    )
    if resp.status_code != 404:
        resp.raise_for_status()


async def _sync_titles(conn: AsyncConnection) -> None:
    """条数不一致就重建；一致时整表补写，自愈改名时写失败留下的旧标题。"""
    client = await es.get_client()
    es_count = (
        await es.request(client, "POST", f"/{settings.es_conversation_index}/_count")
    ).json()["count"]
    pg_count = await conn.scalar(text("SELECT count(*) FROM conversations"))
    if es_count != pg_count:
        log.warning("ES 会话索引与 PG 不一致（ES %s / PG %s），按 PG 重建", es_count, pg_count)
        await _rebuild(conn)
        return
    # 数量一致不代表内容一致：改名时 ES 写失败只记日志，这里整表补写
    await _write_all(conn)


async def _rebuild(conn: AsyncConnection) -> None:
    """删掉重建：索引是派生数据，直接从 conversations 重放。"""
    client = await es.get_client()
    await client.delete(f"/{settings.es_conversation_index}", timeout=settings.es_write_timeout_s)
    resp = await client.put(
        f"/{settings.es_conversation_index}", json=INDEX_BODY, timeout=settings.es_write_timeout_s
    )
    resp.raise_for_status()
    total = await _write_all(conn)
    log.info("ES 会话索引重建完成：%s 条", total)


async def _write_all(conn: AsyncConnection) -> int:
    """整表补写标题，返回写入条数；启动期不需要等 refresh，交给 ES 自动刷新。"""
    total = 0
    async for rows in _iter_titles(conn):
        await es.bulk_docs(settings.es_conversation_index, rows, wait_refresh=False)
        total += len(rows)
    return total


async def _iter_titles(conn: AsyncConnection) -> AsyncIterator[list[tuple[str, dict]]]:
    """按 id 键集翻页取标题；标题为空也写空串，保证索引条数能与 PG 对上。"""
    after = _NIL_UUID
    while True:
        rows = (
            await conn.execute(
                text(
                    """SELECT id, title FROM conversations
                       WHERE id > CAST(:after AS uuid)
                       ORDER BY id LIMIT :limit"""
                ),
                {"after": after, "limit": es.BULK_BATCH},
            )
        ).fetchall()
        if not rows:
            return
        yield [(str(row.id), {"title": row.title or ""}) for row in rows]
        after = str(rows[-1].id)

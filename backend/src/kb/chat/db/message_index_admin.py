"""会话消息索引的建表、对账与批量重放。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from kb.chat.models import Message
from kb.common import es
from kb.common.config import settings
from kb.common.db import get_conn

log = logging.getLogger(__name__)


# 正文与切片用同一套分词：同一句话在两条检索路上切法一致，结果才可比
INDEX_BODY: dict = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            # keyword 才能做「只在本会话 / 排除本会话」的精确过滤
            "conversation_id": {"type": "keyword"},
            "role": {"type": "keyword"},
            "content": {
                "type": "text",
                "analyzer": "ik_max_word",
                "search_analyzer": "ik_smart",
            },
            # _id 是字符串，范围过滤（本会话只看摘要水位之前）要用数值字段
            "message_id": {"type": "long"},
        }
    },
}


async def ensure_index() -> None:
    """等 ES 就绪、建索引，再与 PG 对账；mapping 落后或条数不符时按 PG 重建。"""
    client = await es.get_client()
    await es.wait_ready(client)
    await es.ensure_index(client, settings.es_message_index, INDEX_BODY)
    async with get_conn() as conn:
        locked = await conn.scalar(select(func.pg_try_advisory_xact_lock(es.SYNC_LOCK_KEY)))
        if not locked:
            log.info("另一个进程正在对账 ES 索引，跳过会话消息")
            return
        if await _mapping_stale(client):
            log.warning("会话消息索引 mapping 与代码不一致，按 PG 重建")
            await _rebuild(conn)
            return
        await _rebuild_if_stale(conn)


async def _mapping_stale(client: httpx.AsyncClient) -> bool:
    """代码要求的字段缺失或定义不同即视为落后（新增字段、改分词器都算）。"""
    resp = await es.request(client, "GET", f"/{settings.es_message_index}/_mapping")
    resp.raise_for_status()
    live = next(iter(resp.json().values()))["mappings"]["properties"]
    expected = INDEX_BODY["mappings"]["properties"]
    return any(
        not all((live.get(name) or {}).get(key) == value for key, value in body.items())
        for name, body in expected.items()
    )


async def _rebuild(conn: AsyncConnection) -> None:
    client = await es.get_client()
    await client.delete(f"/{settings.es_message_index}", timeout=settings.es_write_timeout_s)
    resp = await client.put(
        f"/{settings.es_message_index}", json=INDEX_BODY, timeout=settings.es_write_timeout_s
    )
    resp.raise_for_status()
    total = await _write_all(conn)
    log.info("ES 会话消息索引重建完成：%s 条", total)


async def _rebuild_if_stale(conn: AsyncConnection) -> None:
    """ES 条数与 PG 消息数不一致就重建；两边都按同一口径统计。"""
    client = await es.get_client()
    es_count = (await es.request(client, "POST", f"/{settings.es_message_index}/_count")).json()[
        "count"
    ]
    pg_count = await conn.scalar(select(func.count()).select_from(Message))
    if es_count == pg_count:
        return
    log.warning("ES 会话消息索引与 PG 不一致（ES %s / PG %s），按 PG 重建", es_count, pg_count)
    await _rebuild(conn)


async def _write_all(conn: AsyncConnection) -> int:
    """整表重放，启动期不用等 refresh。"""
    total = 0
    async for rows in _iter_rows(conn):
        await es.bulk_docs(settings.es_message_index, rows, wait_refresh=False)
        total += len(rows)
    return total


async def _iter_rows(conn: AsyncConnection) -> AsyncIterator[list[tuple[int, dict]]]:
    """按消息 id 键集翻页，避免大 offset 与新消息错位。"""
    after = 0
    while True:
        rows = (
            await conn.execute(
                select(
                    Message.id,
                    Message.conversation_id,
                    Message.role,
                    Message.content,
                )
                .where(Message.id > after)
                .order_by(Message.id)
                .limit(es.BULK_BATCH)
            )
        ).fetchall()
        if not rows:
            return
        batch = [
            (
                int(row.id),
                {
                    "conversation_id": str(row.conversation_id),
                    "message_id": int(row.id),
                    "role": row.role,
                    "content": row.content or "",
                },
            )
            for row in rows
        ]
        after = batch[-1][0]
        yield batch

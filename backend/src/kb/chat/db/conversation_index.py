"""会话标题的 ES 索引：标题检索、写路径与启动对账；ES 是 PG 的派生数据。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

import httpx
from sqlalchemy import func, lateral, select, true
from sqlalchemy.ext.asyncio import AsyncConnection

from kb.chat.models import Conversation, Message
from kb.common import es
from kb.common.config import settings
from kb.common.db import get_conn

log = logging.getLogger(__name__)

# 标题很短，用与切片同一套分词口径，避免同一句话在两边切法不同。
# 同时索引首条提问原文：标题之后会被模型改写成「目的」，原话仍要能搜到
INDEX_BODY: dict = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            "title": {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"},
            "first_message": {
                "type": "text",
                "analyzer": "ik_max_word",
                "search_analyzer": "ik_smart",
            },
        }
    },
}

# uuid 排序的起点；会话 id 都是 uuid4，用零值做键集游标不会漏数据
_NIL_UUID = "00000000-0000-0000-0000-000000000000"


async def ensure_index() -> None:
    """等 ES 就绪、建索引，再与 PG 对账；mapping 落后就按 PG 重建。"""
    client = await es.get_client()
    await es.wait_ready(client)
    await es.ensure_index(client, settings.es_conversation_index, INDEX_BODY)
    async with get_conn() as conn:
        locked = await conn.scalar(select(func.pg_try_advisory_xact_lock(es.SYNC_LOCK_KEY)))
        if not locked:
            log.info("另一个进程正在对账 ES 索引，跳过会话标题")
            return
        # 索引是派生数据：mapping 与代码对不上时重放比逐个改 mapping 稳
        if await _mapping_stale(client):
            log.warning("会话索引 mapping 与代码不一致，按 PG 重建")
            await _rebuild(conn)
            return
        await _sync_titles(conn)


async def _mapping_stale(client: httpx.AsyncClient) -> bool:
    """代码要求的字段缺失或定义不同即视为落后（新增字段、改分词器都算）。"""
    resp = await es.request(client, "GET", f"/{settings.es_conversation_index}/_mapping")
    resp.raise_for_status()
    live = next(iter(resp.json().values()))["mappings"]["properties"]
    expected = INDEX_BODY["mappings"]["properties"]
    # 只比代码里写死的键：ES 给字段补的内部属性不算落后
    return any(
        not all((live.get(name) or {}).get(key) == value for key, value in body.items())
        for name, body in expected.items()
    )


async def search_titles(query: str, limit: int) -> list[str]:
    """标题与原话的 BM25 检索；标题权重高，改名后按原话也能找回。"""
    client = await es.get_client()
    body = {
        "size": limit,
        "track_total_hits": False,
        "_source": False,
        "query": {"multi_match": {"query": query, "fields": ["title^3", "first_message"]}},
    }
    resp = await es.request(client, "POST", f"/{settings.es_conversation_index}/_search", json=body)
    resp.raise_for_status()
    return [hit["_id"] for hit in resp.json()["hits"]["hits"]]


async def index_title(
    conv_id: str, title: str, *, first_message: str | None = None, create_only: bool = False
) -> None:
    """写一条会话标题并等 refresh，改完立刻能搜到。

    create_only 用于建会话：标题已存在说明改名先落到了 ES，旧标题不能覆盖回去。
    其余写入（改名、起名）只更新 title——整文档覆盖会把 first_message 抹掉。
    """
    client = await es.get_client()
    if create_only:
        await _create_title(client, conv_id, title, first_message)
        return
    updated = await es.request(
        client,
        "POST",
        f"/{settings.es_conversation_index}/_update/{conv_id}",
        params={"refresh": "wait_for"},
        json={"doc": {"title": title}},
        timeout=settings.es_write_timeout_s,
    )
    if updated.status_code == 404:
        # 文档还没建（建会话的索引慢于起名）：带原文补建一次。
        # 改名没有原文，补建会丢 first_message，留给启动对账。
        if first_message is not None:
            await _create_title(client, conv_id, title, first_message)
        return
    updated.raise_for_status()


async def _create_title(
    client: httpx.AsyncClient, conv_id: str, title: str, first_message: str | None
) -> None:
    """建索引文档并等 refresh；已存在（改名先写入）就放弃，别把旧标题覆盖回去。"""
    created = await es.request(
        client,
        "PUT",
        f"/{settings.es_conversation_index}/_doc/{conv_id}",
        params={"refresh": "wait_for", "op_type": "create"},
        json={"title": title, "first_message": first_message or ""},
        timeout=settings.es_write_timeout_s,
    )
    if created.status_code == 409:
        return
    created.raise_for_status()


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
    pg_count = await conn.scalar(select(func.count()).select_from(Conversation))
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
    """按 id 键集翻页取标题与首条提问；空值写空串，保证索引条数能与 PG 对上。"""
    after = _NIL_UUID
    while True:
        first_message = lateral(
            select(Message.content)
            .where(Message.conversation_id == Conversation.id, Message.role == "user")
            .order_by(Message.id)
            .limit(1),
            name="m",
        )
        rows = (
            await conn.execute(
                select(
                    Conversation.id,
                    Conversation.title,
                    first_message.c.content.label("first_message"),
                )
                .select_from(Conversation)
                .outerjoin(first_message, true())
                .where(Conversation.id > after)
                .order_by(Conversation.id)
                .limit(es.BULK_BATCH)
            )
        ).fetchall()
        if not rows:
            return
        batch = [
            (str(row.id), {"title": row.title or "", "first_message": row.first_message or ""})
            for row in rows
        ]
        # 下一页水位取本批最后一条：复用已转换的 payload，不在结果集上取下标
        after = batch[-1][0]
        yield batch

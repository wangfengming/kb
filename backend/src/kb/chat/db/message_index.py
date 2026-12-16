"""会话消息的 ES 索引：历史检索、写路径与启动对账；ES 是 PG 的派生数据。

只索引正文、角色、所属会话与时间；命中后一律回 PG 取正文和会话标题，
所以 ES 里不会有第二份可编辑的正文，也不存在与 PG 漂移的可能。
删除的会话在回表时自然消失（messages 跟着外键级联删除），残留条目无害。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from kb import providers
from kb.chat.models import Conversation, Message
from kb.common import es
from kb.common.config import settings
from kb.common.db import get_conn

log = logging.getLogger(__name__)

# 送进 rerank 的候选文本长度：够用来看出「这条在讲什么」，不至于让长回答稀释相关度
_RERANK_DOC_CHARS = 600
# 会话搜索结果里的命中片段长度：列表只显示一行，给太长会把命中词挤出可视区
_SNIPPET_CHARS = 60
# 片段里的命中标记：用正文不会出现的控制字符，前端据此渲染高亮，不做 HTML 解析
HIT_OPEN = "\u0001"
HIT_CLOSE = "\u0002"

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


@dataclass(frozen=True)
class HistorySearch:
    """一次历史检索的结果；total 是过滤条件下的真实命中数，用来说明「还有多少没给」。"""

    hits: list[HistoryHit]
    total: int


@dataclass(frozen=True)
class HistoryHit:
    """一条历史命中；正文与标题都是回 PG 现读的，不是 ES 的副本。"""

    message_id: int
    conversation_id: str
    conversation_title: str
    role: str
    content: str
    created_at: float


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


async def index_message(conv_id: str, message_id: int, role: str, content: str) -> None:
    """写入一条消息；ES 是派生数据，写失败只影响搜历史，不能让写库这条路径失败。"""
    body = {
        "conversation_id": conv_id,
        "message_id": message_id,
        "role": role,
        "content": content,
    }
    try:
        # 不等 refresh：本轮新消息本来就被「摘要水位之前」这个条件排除在外，
        # 晚一个刷新周期才可检索不影响任何查询；短超时是因为这条写在请求路径上
        await asyncio.wait_for(
            es.bulk_docs(settings.es_message_index, [(message_id, body)], wait_refresh=False),
            timeout=settings.es_index_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 索引失败不能挡住建消息
        log.warning("会话消息写入 ES 失败（%s/%s）：%s", conv_id, message_id, exc)


async def search(
    query: str,
    *,
    conversation_id: str | None = None,
    exclude_conversation_id: str | None = None,
    before_id: int | None = None,
    limit: int,
) -> HistorySearch:
    """关键词检索后回 PG 取正文与标题，按「分数、时间」排序后截断。

    本会话检索传 conversation_id + before_id（摘要水位）：上下文里还在的消息不再返回，
    省的是模型已经看得到的东西。跨会话检索传 exclude_conversation_id。
    候选多取一些：回表可能因为编辑重发、重新生成、删会话而少几条。
    """
    scores, total = await _search_ids(
        query,
        conversation_id=conversation_id,
        exclude_conversation_id=exclude_conversation_id,
        before_id=before_id,
        # 不重排时多取的候选没用，只白扫一遍 ES
        limit=max(limit, settings.history_search_candidates)
        if settings.history_rerank_enabled
        else limit,
    )
    if not scores:
        return HistorySearch([], total)
    loaded = await _load([message_id for message_id, _ in scores])
    # 同分时新的在前：时间统一取 PG 的 created_at，不与写入时间各算一份
    pairs = [(score, loaded[mid]) for mid, score in scores if mid in loaded]
    pairs.sort(key=lambda item: (-item[0], -item[1].created_at))
    hits = [hit for _, hit in pairs]
    if settings.history_rerank_enabled and len(hits) > limit:
        hits = await _rerank(query, hits)
    return HistorySearch(hits[:limit], total)


async def search_conversations(query: str, limit: int) -> list[tuple[str, str]]:
    """按消息内容找会话，返回 (会话 id, 命中片段)，每个会话只留最高分的一条。

    片段用 ES highlight 取：关键词会被 IK 切词，回 PG 找字面位置并不可靠。
    命中段用 HIT_OPEN/HIT_CLOSE 标出，前端按标记切分渲染高亮；片段只是预览，
    正文以会话里的原文为准。
    """
    client = await es.get_client()
    body = {
        # 同一会话可能命中多条消息：多取一些，去重后还要够 limit 个会话
        "size": limit * 5,
        "track_total_hits": False,
        "_source": ["conversation_id"],
        "query": {"match": {"content": {"query": query}}},
        "highlight": {
            "fields": {
                "content": {
                    "fragment_size": _SNIPPET_CHARS,
                    "number_of_fragments": 1,
                    "pre_tags": [HIT_OPEN],
                    "post_tags": [HIT_CLOSE],
                }
            }
        },
    }
    resp = await es.request(
        client,
        "POST",
        f"/{settings.es_message_index}/_search",
        json=body,
        timeout=settings.es_search_timeout_s,
    )
    resp.raise_for_status()
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for hit in resp.json()["hits"]["hits"]:
        conv_id = str(hit["_source"]["conversation_id"])
        if conv_id in seen:
            continue
        seen.add(conv_id)
        fragments = (hit.get("highlight") or {}).get("content") or []
        found.append((conv_id, fragments[0].strip() if fragments else ""))
        if len(found) >= limit:
            break
    return found


def label(hit: HistoryHit) -> str:
    """候选与工具结果共用的时间/会话/角色前缀。

    时间和角色必须进 rerank 的候选文本：「上次」「我那会儿说的」这类指代只有在文本里
    看见时间才判得出哪次更早，否则 cross-encoder 只能比话题相似度。
    """
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(hit.created_at / 1000))
    who = "用户" if hit.role == "user" else "助手"
    title = f"《{hit.conversation_title}》" if hit.conversation_title else "《未命名会话》"
    return f"{when} · {title} · {who}"


async def _rerank(query: str, hits: list[HistoryHit]) -> list[HistoryHit]:
    """在已召回的候选里重排；失败或超时退回 BM25 顺序（同分按时间）。

    这一步只能解决「候选里有、但排得靠后」。BM25 没召回的（换了说法、指代没消解）
    它救不了——那是召回层的问题。
    """
    docs = [f"[{label(hit)}] {hit.content[:_RERANK_DOC_CHARS]}" for hit in hits]
    try:
        ranked = await asyncio.wait_for(
            providers.rerank(query, docs, len(docs)),
            timeout=settings.rerank_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 外部服务失败必须降级，不能拖垮检索
        log.warning("历史检索 rerank 不可用，退回 BM25 顺序：%s", exc)
        return hits
    if not ranked:
        return hits
    return [hits[index] for index, _score in ranked if 0 <= index < len(hits)]


def _search_body(
    query: str,
    *,
    conversation_id: str | None,
    exclude_conversation_id: str | None,
    before_id: int | None,
    limit: int,
) -> dict:
    """查询体：关键词匹配 + 范围过滤；只取 id 与分数，正文回 PG 读。"""
    filters: list[dict] = []
    if conversation_id is not None:
        filters.append({"term": {"conversation_id": conversation_id}})
    if before_id is not None:
        filters.append({"range": {"message_id": {"lte": before_id}}})
    must_not = (
        [{"term": {"conversation_id": exclude_conversation_id}}]
        if exclude_conversation_id is not None
        else []
    )
    return {
        "size": limit,
        # 总数要准：结果被上限截断时，模型得知道「还有多少条没给」
        "track_total_hits": True,
        "_source": ["message_id"],
        "query": {
            "bool": {
                "must": [{"match": {"content": {"query": query}}}],
                "filter": filters,
                "must_not": must_not,
            }
        },
    }


async def _search_ids(
    query: str,
    *,
    conversation_id: str | None,
    exclude_conversation_id: str | None,
    before_id: int | None,
    limit: int,
) -> tuple[list[tuple[int, float]], int]:
    """只取 id 与分数，同时带回真实命中总数；正文回 PG 读。"""
    client = await es.get_client()
    resp = await es.request(
        client,
        "POST",
        f"/{settings.es_message_index}/_search",
        json=_search_body(
            query,
            conversation_id=conversation_id,
            exclude_conversation_id=exclude_conversation_id,
            before_id=before_id,
            limit=limit,
        ),
        timeout=settings.es_search_timeout_s,
    )
    resp.raise_for_status()
    payload = resp.json()
    total = int(payload["hits"]["total"]["value"])
    scores = [
        (int(hit["_source"]["message_id"]), float(hit["_score"])) for hit in payload["hits"]["hits"]
    ]
    return scores, total


async def _load(ids: list[int]) -> dict[int, HistoryHit]:
    """按 id 回表取正文；行已删除或会话已删除的直接跳过，ES 残留不会漏给模型。"""
    async with get_conn() as conn:
        rows = (
            await conn.execute(
                select(
                    Message.id,
                    Message.conversation_id,
                    Message.role,
                    Message.content,
                    Message.created_at,
                    Conversation.title,
                )
                .join(Conversation, Conversation.id == Message.conversation_id)
                .where(Message.id.in_(ids))
            )
        ).fetchall()
    return {
        int(row.id): HistoryHit(
            message_id=int(row.id),
            conversation_id=str(row.conversation_id),
            conversation_title=row.title or "",
            role=row.role,
            content=row.content or "",
            created_at=row.created_at.timestamp() * 1000,
        )
        for row in rows
    }


async def remove_conversation(conv_id: str) -> None:
    """删会话后清掉它的消息条目；索引不存在视为已清空。

    走短超时：删除已经落在 PG 上了，ES 卡住不能把删会话这个动作一起拖住。
    """
    try:
        await asyncio.wait_for(
            es.delete_by_query(settings.es_message_index, {"term": {"conversation_id": conv_id}}),
            timeout=settings.es_index_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 残留由回表过滤与启动对账兜底
        log.warning("会话消息清理失败（%s）：%s", conv_id, exc)


async def remove_messages(conv_id: str, from_id: int) -> None:
    """清掉本会话里 id ≥ from_id 的条目：编辑重发是整段替换，旧条目不删就会继续参与检索。

    删不掉的残留仍会被回表过滤挡住，但那会让命中总数虚高、还占候选位，所以按区间主动清。
    """
    query = {
        "bool": {
            "filter": [
                {"term": {"conversation_id": conv_id}},
                {"range": {"message_id": {"gte": from_id}}},
            ]
        }
    }
    try:
        await asyncio.wait_for(
            es.delete_by_query(settings.es_message_index, query, refresh=False),
            timeout=settings.es_index_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 索引是派生数据，不能因为清理失败让编辑失败
        log.warning("会话消息清理失败（%s ≥ %s）：%s", conv_id, from_id, exc)


async def remove_message(message_id: int) -> None:
    """清单条索引；重新生成会丢弃被覆盖的旧回答。"""
    try:
        await asyncio.wait_for(
            es.delete_by_query(
                settings.es_message_index, {"term": {"message_id": message_id}}, refresh=False
            ),
            timeout=settings.es_index_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 同上，索引失败不影响回答落库
        log.warning("单条消息清理失败（%s）：%s", message_id, exc)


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

"""会话管理：列表检索、改名、删除、历史消息分页，以及标题起名与索引编排。"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from sqlalchemy.engine import Row

from kb.chat.db import conversation_index, message_index
from kb.chat.db import conversations as conversations_db
from kb.chat.db import messages as db
from kb.chat.service import title as title_service
from kb.chat.service import usage as usage_service

log = logging.getLogger(__name__)

# 搜索范围用枚举：带标题也要带正文时值写成 title_and_content，
# 免得 "content" 被读成「只搜正文」
SearchScope = Literal["title", "title_and_content"]


async def list_conversations(limit: int, keyword: str, scope: SearchScope = "title") -> list[dict]:
    """最近会话列表；keyword 匹配标题，scope=title_and_content 时同时匹配消息正文。

    内容命中的会话带一段命中片段，前端据此说明「为什么这条命中」。
    标题命中排在前面：改过的标题是用户认得的名字，比正文里的一句话更接近他要找的会话。
    """
    keyword = keyword.strip()
    if not keyword:
        return [_row_payload(row) for row in await conversations_db.list_recent(limit)]
    found = await _search_conversation_ids(keyword, limit, scope)
    if found is None:
        rows = await conversations_db.list_by_title_like(keyword, limit)
        if scope == "title_and_content":
            extra = await conversations_db.list_by_content_like(keyword, limit)
            rows = _merge_rows(rows, extra, limit)
        return [_row_payload(row) for row in rows]
    ids, snippets = found
    rows = await _rows_in_es_order(ids)
    return [_row_payload(row, snippets.get(str(row.id))) for row in rows]


async def _search_conversation_ids(
    keyword: str, limit: int, scope: SearchScope
) -> tuple[list[str], dict[str, str]] | None:
    """标题命中的会话 id（相关性序）与内容命中片段；ES 不可用返回 None 表示降级。"""
    try:
        ids = await conversation_index.search_titles(keyword, limit)
        if scope != "title_and_content":
            return ids, {}
        content_hits = await message_index.search_conversations(keyword, limit)
    except Exception as exc:  # noqa: BLE001 - 搜索是增强项，失败要降级而不是让列表报错
        log.warning("ES 会话检索不可用，降级为 LIKE：%s", exc)
        return None
    snippets = dict(content_hits)
    merged = list(ids)
    for conv_id, _snippet in content_hits:
        if conv_id not in merged:
            merged.append(conv_id)
    return merged[:limit], snippets


def _merge_rows(primary: list[Row], extra: list[Row], limit: int) -> list[Row]:
    """标题命中在前、内容命中补在后，同一会话只留一条。"""
    seen = {str(row.id) for row in primary}
    merged = list(primary)
    for row in extra:
        if str(row.id) in seen:
            continue
        merged.append(row)
        seen.add(str(row.id))
    return merged[:limit]


async def _rows_in_es_order(ids: list[str]) -> list[Row]:
    """按 id 回表并还原 ES 顺序；ES 里残留的已删会话在这里被丢掉。"""
    rows = await conversations_db.list_by_ids(ids)
    by_id = {row.id: row for row in rows}
    return [by_id[conv_id] for conv_id in ids if conv_id in by_id]


async def ensure_conversation(conv_id: str | None, first_message: str) -> tuple[str, bool]:
    """取或建会话，返回 (会话 id, 是否新建)。

    建会话时不写标题：首轮起名回来前侧栏显示占位词，起名只覆盖还没有标题的会话。
    新建时把首条提问索引丢到后台，不占首 token 时延。
    """
    new_id, created = await conversations_db.ensure_conversation(conv_id)
    if created:
        _index_title_in_background(new_id, first_message)
    return new_id, created


# 标题索引后台任务：不留引用的话，任务对象可能被 GC 提前回收
_title_tasks: set[asyncio.Task[None]] = set()


def _index_title_in_background(conv_id: str, first_message: str) -> None:
    """ES 慢或挂掉时不能拖住 session 事件；失败由 _write_title 记日志。"""
    task = asyncio.create_task(
        _write_title(conv_id, "", first_message=first_message, create_only=True)
    )
    _title_tasks.add(task)
    task.add_done_callback(_title_tasks.discard)


# 起名任务独立于本轮响应：用户中途停止或断开，标题也要写完
_generated_titles: set[asyncio.Task[str | None]] = set()


def start_title_generation(conv_id: str, message: str) -> asyncio.Task[str | None]:
    """首问起名并回写；任务自己落库与索引，返回值供本轮 SSE 推送。"""
    task = asyncio.create_task(_generate_and_store_title(conv_id, message))
    _generated_titles.add(task)
    task.add_done_callback(_title_done)
    return task


async def _generate_and_store_title(conv_id: str, message: str) -> str | None:
    """起名失败保留派生标题；用户改过名或会话已删则不覆盖，也不写索引。"""
    title, usage = await title_service.generate_title(message)
    try:
        await usage_service.record(conv_id, usage)
    except Exception as exc:  # noqa: BLE001 - 记账失败不能影响标题落库
        log.warning("标题用量记账失败：%s", exc)
    if title is None:
        return None
    if not await conversations_db.set_generated_title(conv_id, title):
        return None
    # 带原文写入：建会话的索引任务若还没落地，这里能把文档补出来
    await _write_title(conv_id, title, first_message=message)
    return title


def _title_done(task: asyncio.Task[str | None]) -> None:
    """异常必须在这里消费掉：没人读 result 时，asyncio 会打出未处理异常。"""
    _generated_titles.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.warning("会话标题任务失败：%s", error)


async def rename_conversation(conv_id: str, title: str) -> bool:
    """改会话标题；会话不存在返回 False。"""
    title = title.strip()
    renamed = await conversations_db.rename_conversation(conv_id, title)
    if renamed:
        # 与落库口径一致：db 里截到 80 个字符
        await _write_title(conv_id, title[:80])
    return renamed


async def delete_conversation(conv_id: str) -> bool:
    """删除会话及其全部消息；会话不存在返回 False。"""
    deleted = await conversations_db.delete_conversation(conv_id)
    if deleted:
        await _remove_title(conv_id)
        await _remove_messages(conv_id)
    return deleted


async def _write_title(
    conv_id: str, title: str, *, first_message: str | None = None, create_only: bool = False
) -> None:
    """写标题索引；ES 是派生数据，写失败只影响搜索，不影响会话本身。"""
    try:
        await conversation_index.index_title(
            conv_id, title, first_message=first_message, create_only=create_only
        )
    except Exception as exc:  # noqa: BLE001 - 标题索引失败不能挡住建会话与改名
        log.warning("会话标题写入 ES 失败（%s）：%s", conv_id, exc)


async def _remove_title(conv_id: str) -> None:
    """清标题索引；残留条目会让下次启动按数量对账时全量重建。"""
    try:
        await conversation_index.remove_title(conv_id)
    except Exception as exc:  # noqa: BLE001 - 会话已经删掉，索引失败不该回滚删除
        log.warning("会话标题从 ES 删除失败（%s）：%s", conv_id, exc)


async def _remove_messages(conv_id: str) -> None:
    """清消息索引；不清也不影响正确性（回表查不到就跳过），只是别让残留越积越多。"""
    try:
        await message_index.remove_conversation(conv_id)
    except Exception as exc:  # noqa: BLE001 - 会话已经删掉，索引失败不该回滚删除
        log.warning("会话消息从 ES 删除失败（%s）：%s", conv_id, exc)


async def list_messages(conv_id: str, limit: int, before: int | None) -> dict:
    """历史消息分页；before 传当前最早一条 id 向上翻页。"""
    rows = await db.list_messages_before(conv_id, before, limit)
    ordered = list(reversed(rows))
    return {
        "messages": [_message_payload(row) for row in ordered],
        "has_more": len(rows) == limit,
    }


def _message_payload(row: Row) -> dict:
    """单条消息的响应字段。"""
    return {
        "id": row.id,
        "role": row.role,
        "content": row.content,
        "route": row.route,
        "sources": row.sources,
        "trace": row.trace,
        "latency_ms": row.latency_ms,
        "created_at": row.created_at.isoformat(),
        "stopped": bool(row.stopped),
    }


def _row_payload(row: Row, snippet: str | None = None) -> dict:
    """单条会话的响应字段；内容命中时附带命中片段。"""
    payload = {
        "id": row.id,
        "title": row.title or "新会话",
        "message_count": row.message_count,
        "last_active_at": row.last_active_at.isoformat(),
    }
    if snippet:
        payload["snippet"] = snippet
    return payload

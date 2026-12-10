"""会话管理：列表检索、改名、删除与历史消息分页。"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.engine import Row

from kb.chat import conversation_index, conversations_db, db

log = logging.getLogger(__name__)


async def list_conversations(limit: int, keyword: str) -> list[dict]:
    """最近会话列表；keyword 只匹配标题，走 ES，不可用时降级为标题 LIKE。"""
    keyword = keyword.strip()
    if not keyword:
        rows = await conversations_db.list_recent(limit)
    else:
        ids = await _search_title_ids(keyword, limit)
        if ids is None:
            rows = await conversations_db.list_by_title_like(keyword, limit)
        else:
            rows = await _rows_in_es_order(ids)
    return [_row_payload(row) for row in rows]


async def _search_title_ids(keyword: str, limit: int) -> list[str] | None:
    """标题命中的会话 id，保持 ES 的相关性顺序；ES 不可用时返回 None 表示降级。"""
    try:
        return await conversation_index.search_titles(keyword, limit)
    except Exception as exc:  # noqa: BLE001 - 搜索是增强项，失败要降级而不是让列表报错
        log.warning("ES 标题检索不可用，降级为标题 LIKE：%s", exc)
        return None


async def _rows_in_es_order(ids: list[str]) -> list[Row]:
    """按 id 回表并还原 ES 顺序；ES 里残留的已删会话在这里被丢掉。"""
    rows = await conversations_db.list_by_ids(ids)
    by_id = {row.id: row for row in rows}
    return [by_id[conv_id] for conv_id in ids if conv_id in by_id]


async def ensure_conversation(conv_id: str | None, title: str) -> str:
    """取或建会话；新建时把标题索引丢到后台，不占首 token 时延。"""
    new_id, stored_title = await conversations_db.ensure_conversation(conv_id, title)
    if stored_title is not None:
        _index_title_in_background(new_id, stored_title)
    return new_id


# 标题索引后台任务：不留引用的话，任务对象可能被 GC 提前回收
_title_tasks: set[asyncio.Task[None]] = set()


def _index_title_in_background(conv_id: str, title: str) -> None:
    """ES 慢或挂掉时不能拖住 session 事件；失败由 _write_title 记日志。"""
    task = asyncio.create_task(_write_title(conv_id, title, create_only=True))
    _title_tasks.add(task)
    task.add_done_callback(_title_tasks.discard)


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
    return deleted


async def _write_title(conv_id: str, title: str, *, create_only: bool = False) -> None:
    """写标题索引；ES 是派生数据，写失败只影响搜索，不影响会话本身。"""
    try:
        await conversation_index.index_title(conv_id, title, create_only=create_only)
    except Exception as exc:  # noqa: BLE001 - 标题索引失败不能挡住建会话与改名
        log.warning("会话标题写入 ES 失败（%s）：%s", conv_id, exc)


async def _remove_title(conv_id: str) -> None:
    """清标题索引；残留条目会让下次启动按数量对账时全量重建。"""
    try:
        await conversation_index.remove_title(conv_id)
    except Exception as exc:  # noqa: BLE001 - 会话已经删掉，索引失败不该回滚删除
        log.warning("会话标题从 ES 删除失败（%s）：%s", conv_id, exc)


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
    }


def _row_payload(row: Row) -> dict:
    """单条会话的响应字段。"""
    return {
        "id": row.id,
        "title": row.title or "未命名会话",
        "message_count": row.message_count,
        "last_active_at": row.last_active_at.isoformat(),
    }

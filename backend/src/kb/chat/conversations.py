"""会话管理：列表检索、改名、删除与历史消息分页。"""

from __future__ import annotations

from sqlalchemy.engine import Row

from kb.chat import conversations_db, db


async def list_conversations(limit: int, keyword: str) -> list[dict]:
    """最近会话列表；keyword 命中标题或消息内容。"""
    rows = await conversations_db.list_conversations(limit, keyword)
    return [
        {
            "id": row.id,
            "title": row.title or "未命名会话",
            "message_count": row.message_count,
            "last_active_at": row.last_active_at.isoformat(),
            "snippet": row.snippet,
        }
        for row in rows
    ]


async def rename_conversation(conv_id: str, title: str) -> bool:
    """改会话标题；会话不存在返回 False。"""
    return await conversations_db.rename_conversation(conv_id, title)


async def delete_conversation(conv_id: str) -> bool:
    """删除会话及其全部消息；会话不存在返回 False。"""
    return await conversations_db.delete_conversation(conv_id)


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

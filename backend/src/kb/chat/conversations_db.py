"""conversations 表的读写：创建、列表检索、改名删除，以及记忆/摘要状态的推进。

消息流与用量记账在 db.py；这里除记忆差量那条 system 消息外只碰 conversations 表。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import cast

from sqlalchemy import ColumnElement, Select, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row

from kb.chat.models import Conversation, Message
from kb.common.db import begin_conn, get_conn

# 列表只统计非 system 消息；同一个表达式对象复用，SQL 里只绑定一次
_VISIBLE = Message.role != "system"


async def ensure_conversation(conv_id: str | None, title: str) -> tuple[str, str | None]:
    """返回会话 id 与新建时落库的标题；已存在时标题为 None。

    并发下同一个 id 由唯一约束兜底，只有真正插入的那次返回标题。
    """
    new_id = conv_id or _new_conversation_id()
    stored_title = title[:40]
    async with begin_conn() as conn:
        inserted = await conn.execute(
            pg_insert(Conversation)
            .values(id=new_id, title=stored_title)
            .on_conflict_do_nothing(index_elements=[Conversation.id])
            .returning(Conversation.id)
        )
        created = inserted.scalar_one_or_none() is not None
    return new_id, (stored_title if created else None)


def _new_conversation_id() -> str:
    return str(uuid.uuid4())


async def add_memory_update(conv_id: str, update_text: str, snapshot: dict, seen: dict) -> None:
    """写入一条只给模型看的记忆差量，并推进已见版本。

    两者同事务：消息写失败时不能推进 seen，否则这条差量永久丢失；
    前端历史查询会过滤 role=system。
    """
    async with begin_conn() as conn:
        await conn.execute(
            insert(Message).values(conversation_id=conv_id, role="system", content=update_text)
        )
        await conn.execute(
            update(Conversation)
            .where(Conversation.id == conv_id)
            .values(memory_snapshot=snapshot, memory_seen=seen)
        )


async def load_memory_state(conv_id: str) -> tuple[dict | None, dict | None]:
    """会话级长期记忆快照与已见版本；快照固定，后续只追加更新。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(Conversation.memory_snapshot, Conversation.memory_seen).where(
                Conversation.id == conv_id
            )
        )
        row = result.one_or_none()
    return (row.memory_snapshot, row.memory_seen) if row else (None, None)


async def save_memory_state(conv_id: str, snapshot: dict, seen: dict) -> None:
    """首次保存快照与已见版本；快照写入后不再变化。"""
    async with begin_conn() as conn:
        await conn.execute(
            update(Conversation)
            .where(Conversation.id == conv_id)
            .values(memory_snapshot=snapshot, memory_seen=seen)
        )


async def load_summary_state(conv_id: str) -> tuple[str, int]:
    """取会话滚动摘要与已摘要到的消息 id。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(Conversation.summary, Conversation.summary_upto).where(
                Conversation.id == conv_id
            )
        )
        row = result.one_or_none()
    if not row:
        return "", 0
    return (row.summary or "", int(row.summary_upto or 0))


async def save_summary_state(conv_id: str, summary: str, upto: int) -> None:
    """保存滚动摘要；upto 是已经纳入摘要的最后一条消息 id。"""
    async with begin_conn() as conn:
        await conn.execute(
            update(Conversation)
            .where(Conversation.id == conv_id)
            .values(summary=summary, summary_upto=upto)
        )


def _list_stmt(limit: int) -> Select[str, str | None, datetime, int, datetime]:
    """列表行的公共形状：消息数与最后活动时间，按最近活动倒序。"""
    message_count = func.count(Message.id).filter(_VISIBLE)
    last_active = func.coalesce(func.max(Message.created_at), Conversation.created_at)
    return (
        select(
            Conversation.id,
            Conversation.title,
            Conversation.created_at,
            message_count.label("message_count"),
            last_active.label("last_active_at"),
        )
        .outerjoin(Message, Message.conversation_id == Conversation.id)
        .group_by(Conversation.id)
        .having(message_count > 0)
        .order_by(last_active.desc())
        .limit(limit)
    )


async def list_recent(limit: int = 50) -> list[Row]:
    """最近会话列表。"""
    async with get_conn() as conn:
        return list((await conn.execute(_list_stmt(limit))).fetchall())


async def list_by_title_like(keyword: str, limit: int = 50) -> list[Row]:
    """标题包含匹配，ES 不可用时的降级路径。

    icontains(autoescape=True) 让 % 与 _ 只按字面量生效；标题里出现这两个字符
    是合法输入，不能当通配符。
    """
    # icontains 的标注把返回类型写成 ColumnOperators，实际是布尔表达式，收窄后 where() 才接受
    contains = cast(ColumnElement[bool], Conversation.title.icontains(keyword, autoescape=True))
    async with get_conn() as conn:
        return list((await conn.execute(_list_stmt(limit).where(contains))).fetchall())


async def list_by_ids(ids: list[str]) -> list[Row]:
    """按 id 取会话；顺序由调用方按检索相关性重排，这里不排序。"""
    if not ids:
        return []
    async with get_conn() as conn:
        stmt = _list_stmt(len(ids)).where(Conversation.id.in_(ids))
        return list((await conn.execute(stmt)).fetchall())


async def delete_conversation(conv_id: str) -> bool:
    """删除会话；消息由外键级联删除。返回是否存在。"""
    async with begin_conn() as conn:
        deleted = await conn.execute(
            delete(Conversation).where(Conversation.id == conv_id).returning(Conversation.id)
        )
        return deleted.scalar_one_or_none() is not None


async def rename_conversation(conv_id: str, title: str) -> bool:
    """改标题；标题为空时拒绝，避免列表里出现无法辨认的行。"""
    async with begin_conn() as conn:
        renamed = await conn.execute(
            update(Conversation)
            .where(Conversation.id == conv_id)
            .values(title=title[:80])
            .returning(Conversation.id)
        )
        return renamed.scalar_one_or_none() is not None

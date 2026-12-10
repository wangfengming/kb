"""conversations 表的读写：创建、列表检索、改名删除，以及记忆/摘要状态的推进。

消息流与用量记账在 db.py；这里除记忆差量那条 system 消息外只碰 conversations 表。
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    ColumnOperators,
    delete,
    func,
    insert,
    null,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row

from kb.chat.models import Conversation, Message
from kb.common.db import begin_conn, get_conn

# 列表与回显都只看非 system 消息；同一个表达式对象复用，SQL 里只绑定一次
_VISIBLE = Message.role != "system"


async def ensure_conversation(conv_id: str | None, title: str) -> str:
    """返回可用的会话 id；不存在或未传入时新建，并发下由唯一约束兜底。"""
    new_id = conv_id or _new_conversation_id()
    async with begin_conn() as conn:
        await conn.execute(
            pg_insert(Conversation)
            .values(id=new_id, title=title[:40])
            .on_conflict_do_nothing(index_elements=[Conversation.id])
        )
    return new_id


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


def _snippet_subquery(keyword: str) -> ColumnElement[Any]:
    """搜索回显：取命中关键词的一条消息正文；无关键词给常量 NULL，省掉逐行扫描。"""
    if not keyword:
        return null()
    return (
        select(func.left(Message.content, 160))
        .where(
            Message.conversation_id == Conversation.id,
            _VISIBLE,
            _contains(Message.content, keyword),
        )
        .order_by(Message.id.desc())
        .limit(1)
        .correlate(Conversation)
        .scalar_subquery()
    )


def _keyword_filter(keyword: str) -> ColumnElement[bool]:
    """标题命中，或本会话里有消息正文命中；EXISTS 不给列表行做笛卡尔放大。"""
    in_messages = (
        select(Message.id)
        .where(
            Message.conversation_id == Conversation.id,
            _VISIBLE,
            _contains(Message.content, keyword),
        )
        .correlate(Conversation)
        .exists()
    )
    return or_(_contains(Conversation.title, keyword), in_messages)


async def list_conversations(limit: int = 50, keyword: str = "") -> list[Row]:
    """会话列表：带消息数与最后活动时间，按最近活动倒序。

    传 keyword 时按标题或消息内容模糊匹配，并带回命中的那一段做摘要；
    contains(autoescape=True) 负责转义 % 与 _，不再手写通配符转义。
    """
    keyword = keyword.strip()
    message_count = func.count(Message.id).filter(_VISIBLE)
    last_active = func.coalesce(func.max(Message.created_at), Conversation.created_at)
    stmt = (
        select(
            Conversation.id,
            Conversation.title,
            Conversation.created_at,
            message_count.label("message_count"),
            last_active.label("last_active_at"),
            _snippet_subquery(keyword).label("snippet"),
        )
        .outerjoin(Message, Message.conversation_id == Conversation.id)
        .group_by(Conversation.id)
        .having(message_count > 0)
        .order_by(last_active.desc())
        .limit(limit)
    )
    if keyword:
        stmt = stmt.where(_keyword_filter(keyword))
    async with get_conn() as conn:
        return list((await conn.execute(stmt)).fetchall())


def _contains(column: ColumnOperators, keyword: str) -> ColumnElement[bool]:
    """不区分大小写的包含匹配；autoescape 让 % 与 _ 只按字面量生效。"""
    # icontains 的标注把返回类型写成 ColumnOperators，实际是布尔表达式，
    # 这里收窄回 ColumnElement[bool]，否则 where() 不接受
    return cast(ColumnElement[bool], column.icontains(keyword, autoescape=True))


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

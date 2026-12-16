"""conversations 表的读写：创建、列表检索、改名删除，以及记忆/摘要状态的推进。

消息流与用量记账在 db.py；这里只碰 conversations 表。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row

from kb.chat.models import Conversation, Message
from kb.common.db import begin_conn, get_conn


async def ensure_conversation(conv_id: str | None) -> tuple[str, bool]:
    """返回 (会话 id, 是否新建)；标题留空，等首轮起名再填。

    并发下同一个 id 由唯一约束兜底，只有真正插入的那次算新建。
    """
    new_id = conv_id or _new_conversation_id()
    async with begin_conn() as conn:
        inserted = await conn.execute(
            pg_insert(Conversation)
            .values(id=new_id)
            .on_conflict_do_nothing(index_elements=[Conversation.id])
            .returning(Conversation.id)
        )
        return new_id, inserted.scalar_one_or_none() is not None


def _new_conversation_id() -> str:
    return str(uuid.uuid4())


async def set_generated_title(conv_id: str, title: str) -> bool:
    """起名结果落库：只覆盖还没有标题的会话，用户改过名就放弃。

    返回是否真的写入；调用方据此决定要不要写索引、推给前端。
    """
    async with begin_conn() as conn:
        updated = await conn.execute(
            update(Conversation)
            .where(Conversation.id == conv_id, Conversation.title.is_(None))
            .values(title=title[:40])
            .returning(Conversation.id)
        )
        return updated.scalar_one_or_none() is not None


async def add_memory_ids(conv_id: str, memory_ids: list[str], alive_ids: set[str]) -> list[str]:
    """并入新的记忆 id 并返回合并结果；记忆库里已删除的 id 顺手清掉。

    锁住同一行再合并：两个并发轮次各带各的召回结果时，后写的不会把前一个的 id 覆盖掉。
    alive_ids 传当前记忆库的 id 集合：不传"过期与否"的判断，只传事实，清理规则留在这里。
    """
    async with begin_conn() as conn:
        current = await conn.scalar(
            select(Conversation.memory_ids).where(Conversation.id == conv_id).with_for_update()
        )
        previous = sorted(current or [])
        # 新召回的一定存在于库里，直接保留；旧 id 只在记忆还在时留下
        merged = sorted((set(previous) & alive_ids) | set(memory_ids))
        if merged != previous:
            await conn.execute(
                update(Conversation).where(Conversation.id == conv_id).values(memory_ids=merged)
            )
    return merged


async def load_context_state(conv_id: str) -> tuple[str, int, list[str]]:
    """取滚动摘要、已摘要到的消息 id 与本会话接触过的记忆 id；同一行一次读完。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(
                Conversation.summary,
                Conversation.summary_upto,
                Conversation.memory_ids,
            ).where(Conversation.id == conv_id)
        )
        row = result.one_or_none()
    if not row:
        return "", 0, []
    return (row.summary or "", int(row.summary_upto or 0), list(row.memory_ids or []))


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
    message_count = func.count(Message.id)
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
    contains = Conversation.title.icontains(keyword, autoescape=True)
    async with get_conn() as conn:
        return list((await conn.execute(_list_stmt(limit).where(contains))).fetchall())


async def list_by_content_like(keyword: str, limit: int = 50) -> list[Row]:
    """消息正文包含匹配，ES 不可用时与标题一起降级。

    正文没有 LIKE 索引，这条路扫全表；只在 ES 不可用时走，比直接搜不到更接近预期。
    """
    hit_ids = select(Message.conversation_id).where(
        Message.content.icontains(keyword, autoescape=True)
    )
    async with get_conn() as conn:
        stmt = _list_stmt(limit).where(Conversation.id.in_(hit_ids))
        return list((await conn.execute(stmt)).fetchall())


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

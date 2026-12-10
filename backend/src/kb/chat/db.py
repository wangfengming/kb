"""messages 的读写与用量记账：简单读写走 ORM，窗口聚合保留 SQL。"""

from __future__ import annotations

from sqlalchemy import delete, func, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row

from kb.chat.models import ConversationUsage, Message
from kb.common.db import begin_conn, get_conn

HISTORY_LIMIT = 100


async def add_user_message(conv_id: str, content: str, rewritten_query: str | None) -> int:
    """用户消息；返回 id，供理解结束后补记独立问题。"""
    async with begin_conn() as conn:
        new_id = await conn.scalar(
            insert(Message)
            .values(
                conversation_id=conv_id,
                role="user",
                content=content,
                rewritten_query=rewritten_query,
            )
            .returning(Message.id)
        )
        # INSERT ... RETURNING 必然回一行；None 只可能是驱动异常，显式拦下而不是写 0
        assert new_id is not None
        return int(new_id)


async def set_rewritten_query(message_id: int, rewritten: str) -> None:
    """补记改写后的独立问题。"""
    async with begin_conn() as conn:
        await conn.execute(
            update(Message).where(Message.id == message_id).values(rewritten_query=rewritten)
        )


async def add_assistant_message(
    conv_id: str, content: str, route: str, meta: dict, usage: dict
) -> None:
    """助手消息与本轮用量同事务；消息写失败时不能把用量计入会话。"""
    async with begin_conn() as conn:
        await conn.execute(
            insert(Message).values(
                conversation_id=conv_id,
                role="assistant",
                content=content,
                route=route,
                confidence=meta.get("confidence"),
                route_reason=meta.get("reason"),
                probe_top1=meta.get("probe_top1"),
                sources=meta.get("sources") or [],
                trace=meta.get("trace"),
                latency_ms=meta.get("latency_ms"),
                usage=usage,
            )
        )
        await conn.execute(_upsert_usage(conv_id, usage))


def _upsert_usage(conv_id: str, usage: dict) -> Insert:
    """会话累计用量累加；键名是供应商口径，列名是记账口径。"""
    prompt = usage.get("prompt_tokens", 0)
    completion = usage.get("completion_tokens", 0)
    hit = usage.get("prompt_cache_hit_tokens", 0)
    miss = usage.get("prompt_cache_miss_tokens", 0)
    return (
        pg_insert(ConversationUsage)
        .values(
            conversation_id=conv_id,
            input_tokens=prompt,
            output_tokens=completion,
            cache_hit_tokens=hit,
            cache_miss_tokens=miss,
        )
        .on_conflict_do_update(
            index_elements=[ConversationUsage.conversation_id],
            set_={
                "input_tokens": ConversationUsage.input_tokens + prompt,
                "output_tokens": ConversationUsage.output_tokens + completion,
                "cache_hit_tokens": ConversationUsage.cache_hit_tokens + hit,
                "cache_miss_tokens": ConversationUsage.cache_miss_tokens + miss,
                "updated_at": func.now(),
            },
        )
    )


async def load_history(conv_id: str, after_id: int = 0) -> list[dict]:
    """取摘要之后的消息；system 上下文即使早于摘要也保留。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(Message.id, Message.role, Message.content, Message.route)
            .where(
                Message.conversation_id == conv_id,
                or_(Message.id > after_id, Message.role == "system"),
            )
            .order_by(Message.id.desc())
            .limit(HISTORY_LIMIT)
        )
        rows = result.fetchall()
    return [
        {"id": row.id, "role": row.role, "content": row.content, "route": row.route}
        for row in reversed(rows)
    ]


async def load_retained_messages(conv_id: str, upto: int) -> list[Row]:
    """摘要之后仍在上下文里的消息；早于摘要的 system 记忆更新也会保留。

    与 load_history 的取数范围一致，自动压缩判断和用量展示共用这一份口径。
    """
    async with get_conn() as conn:
        result = await conn.execute(
            select(Message.id, Message.role, Message.content)
            .where(
                Message.conversation_id == conv_id,
                or_(Message.id > upto, Message.role == "system"),
            )
            .order_by(Message.id.desc())
            .limit(HISTORY_LIMIT)
        )
        return list(reversed(result.fetchall()))


async def load_usage_context(conv_id: str) -> tuple[str, list[str]] | None:
    """取摘要与保留上下文的正文；会话不存在返回 None。

    一条 SQL 完成，保证摘要水位和消息列表来自同一快照；
    LEFT JOIN LATERAL 是 PG 专属写法，保留 text()。
    """
    async with get_conn() as conn:
        result = await conn.execute(
            text(
                """SELECT c.summary,
                          COALESCE(array_agg(m.content ORDER BY m.id)
                                   FILTER (WHERE m.content IS NOT NULL), '{}'::text[]) AS contents
                     FROM conversations c
                     LEFT JOIN LATERAL (
                       SELECT id, content FROM messages
                        WHERE conversation_id = c.id
                          AND (id > COALESCE(c.summary_upto, 0) OR role = 'system')
                        ORDER BY id DESC
                        LIMIT :limit
                     ) m ON true
                    WHERE c.id = :conv_id
                    GROUP BY c.id, c.summary"""
            ),
            {"conv_id": conv_id, "limit": HISTORY_LIMIT},
        )
        row = result.one_or_none()
    if row is None:
        return None
    return row.summary or "", list(row.contents or [])


async def load_usage(conv_id: str) -> dict | None:
    """会话累计用量；没有记录时返回 None，由调用方补 0。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(
                ConversationUsage.input_tokens,
                ConversationUsage.output_tokens,
                ConversationUsage.cache_hit_tokens,
                ConversationUsage.cache_miss_tokens,
            ).where(ConversationUsage.conversation_id == conv_id)
        )
        row = result.one_or_none()
    return dict(row._mapping) if row else None


async def last_assistant_id(conv_id: str) -> int | None:
    """最近一条助手消息的 id；重新生成时要把它替换掉。"""
    async with get_conn() as conn:
        return await conn.scalar(
            select(Message.id)
            .where(Message.conversation_id == conv_id, Message.role == "assistant")
            .order_by(Message.id.desc())
            .limit(1)
        )


async def delete_message(message_id: int) -> None:
    """删单条消息；用于重新生成后丢弃被覆盖的旧回答。"""
    async with begin_conn() as conn:
        await conn.execute(delete(Message).where(Message.id == message_id))


async def list_messages(conv_id: str, limit: int = 200) -> list[Row]:
    """按时间正序读取会话消息，最多 limit 条。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(
                Message.id,
                Message.role,
                Message.content,
                Message.route,
                Message.sources,
                Message.trace,
                Message.latency_ms,
                Message.created_at,
            )
            .where(Message.conversation_id == conv_id, Message.role != "system")
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(result.fetchall())


async def list_messages_before(conv_id: str, before_id: int | None, limit: int) -> list[Row]:
    """向上翻页：取比 before_id 更早的 limit 条，仍按倒序返回。"""
    conditions = [Message.conversation_id == conv_id, Message.role != "system"]
    if before_id is not None:
        conditions.append(Message.id < before_id)
    async with get_conn() as conn:
        result = await conn.execute(
            select(
                Message.id,
                Message.role,
                Message.content,
                Message.route,
                Message.sources,
                Message.trace,
                Message.latency_ms,
                Message.created_at,
            )
            .where(*conditions)
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(result.fetchall())

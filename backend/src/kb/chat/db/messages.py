"""messages 的读写与用量记账。"""

from __future__ import annotations

from sqlalchemy import Select, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row

from kb.chat.db import message_index
from kb.chat.models import Conversation, ConversationUsage, Message
from kb.common.db import begin_conn, get_conn
from kb.common.errors import Rejected

# 单次加载的消息条数上限。按"700 条 × 约 190 字 ≈ 128k token 高水位"取值：
# 让 token 预算先于条数生效，否则会出现「预算还没用完，更早的消息已经读不到」的盲区
HISTORY_LIMIT = 700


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
        # INSERT ... RETURNING 必然回一行；None 或非 int 只可能是驱动异常，显式拦下而不是写 0
        assert isinstance(new_id, int)
    # 写库提交后再进索引：ES 是派生数据，失败只影响搜历史，不影响这条消息本身
    await message_index.index_message(conv_id, new_id, "user", content)
    return new_id


async def set_rewritten_query(message_id: int, rewritten: str) -> None:
    """补记改写后的独立问题。"""
    async with begin_conn() as conn:
        await conn.execute(
            update(Message).where(Message.id == message_id).values(rewritten_query=rewritten)
        )


async def add_assistant_message(
    conv_id: str,
    content: str,
    route: str,
    meta: dict,
    usage: dict,
    stopped: bool = False,
) -> int:
    """助手消息与本轮用量同事务；消息写失败时不能把用量计入会话。

    stopped=True 表示用户主动停止，content 是已经流出去的那一段。
    返回消息 id，供写索引用（回答也要能被「搜历史」找到）。
    """
    async with begin_conn() as conn:
        new_id = await conn.scalar(
            insert(Message)
            .values(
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
                stopped=stopped,
            )
            .returning(Message.id)
        )
        await conn.execute(upsert_usage(conv_id, usage))
        assert isinstance(new_id, int)
    await message_index.index_message(conv_id, new_id, "assistant", content)
    return new_id


async def add_usage(conv_id: str, usage: dict) -> None:
    """只累加会话用量，不写消息；后台起名与记忆抽取用。

    后台任务可能比会话删除晚结束，会话已不存在时直接跳过，不留下孤儿用量。
    """
    async with begin_conn() as conn:
        exists = await conn.scalar(select(Conversation.id).where(Conversation.id == conv_id))
        if exists is None:
            return
        await conn.execute(upsert_usage(conv_id, usage))


def upsert_usage(conv_id: str, usage: dict) -> Insert:
    """会话累计用量累加；键名是供应商口径，列名是记账口径。续写路径也复用它。"""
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


async def load_history(conv_id: str, after_id: int = 0, before_id: int | None = None) -> list[dict]:
    """取摘要之后的消息，按时间正序返回。

    记忆差量已不在 messages 里，这里只剩一段 id 区间，反向索引扫描扫够条数就停。
    before_id 给编辑用：历史停在原提问之前，新的提问由本轮单独追加。
    """
    conditions = [Message.conversation_id == conv_id, Message.id > after_id]
    if before_id is not None:
        conditions.append(Message.id < before_id)
    async with get_conn() as conn:
        result = await conn.execute(
            select(Message.id, Message.role, Message.content, Message.route)
            .where(*conditions)
            .order_by(Message.id.desc())
            .limit(HISTORY_LIMIT)
        )
        rows = result.fetchall()
    return [
        {"id": row.id, "role": row.role, "content": row.content, "route": row.route}
        for row in reversed(rows)
    ]


def _retained_rows(conv_id: str, upto: int, before_id: int | None = None) -> Select[int, str, str]:
    """摘要之后仍在上下文里的消息；自动压缩与用量展示共用这一份窗口。"""
    stmt = (
        select(Message.id, Message.role, Message.content)
        .where(Message.conversation_id == conv_id, Message.id > upto)
        .order_by(Message.id.desc())
        .limit(HISTORY_LIMIT)
    )
    return stmt.where(Message.id < before_id) if before_id is not None else stmt


async def load_retained_messages(
    conv_id: str, upto: int, *, before_id: int | None = None
) -> list[Row]:
    """摘要之后仍在上下文里的消息，按时间正序返回。

    与 load_history 的取数范围一致，自动压缩判断和用量展示共用这一份口径。
    """
    async with get_conn() as conn:
        result = await conn.execute(_retained_rows(conv_id, upto, before_id))
        return list(reversed(result.fetchall()))


async def load_usage_context(conv_id: str) -> tuple[str, list[str], list[str]] | None:
    """取摘要、本会话接触过的记忆 id 与保留上下文的正文；会话不存在返回 None。

    水位只用于界面估算，不要求与消息严格同一快照：拆成两条简单查询，
    多一次回表换掉 LATERAL + 聚合，可读性更好。
    """
    async with get_conn() as conn:
        conv = (
            await conn.execute(
                select(
                    Conversation.summary,
                    Conversation.memory_ids,
                    Conversation.summary_upto,
                ).where(Conversation.id == conv_id)
            )
        ).one_or_none()
        if conv is None:
            return None
        rows = (await conn.execute(_retained_rows(conv_id, conv.summary_upto or 0))).fetchall()
        contents = [row.content for row in reversed(rows)]
    return conv.summary or "", list(conv.memory_ids or []), contents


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


async def last_answer_id(conv_id: str) -> int | None:
    """最后一条提问之后的回答 id；重新生成只替换这一条，不碰更早的轮次。

    停止生成会留下没有回答的提问，此时返回 None，避免把上一轮的回答删掉。
    """
    async with get_conn() as conn:
        last_user = await conn.scalar(
            select(func.max(Message.id)).where(
                Message.conversation_id == conv_id, Message.role == "user"
            )
        )
        return await conn.scalar(
            select(Message.id)
            .where(
                Message.conversation_id == conv_id,
                Message.role == "assistant",
                Message.id > (last_user or 0),
            )
            .order_by(Message.id.desc())
            .limit(1)
        )


async def last_user_message_id(conv_id: str) -> int | None:
    """最后一条提问的 id；编辑重发只允许改这一条。"""
    async with get_conn() as conn:
        return await conn.scalar(_last_user_stmt(conv_id))


def _last_user_stmt(conv_id: str) -> Select[int]:
    return (
        select(Message.id)
        .where(Message.conversation_id == conv_id, Message.role == "user")
        .order_by(Message.id.desc())
        .limit(1)
    )


async def replace_turn(conv_id: str, message_id: int, content: str) -> int:
    """同一事务内确认并替换末轮；目标已经变化时拒绝，保留其他请求的消息。"""
    async with begin_conn() as conn:
        # 锁与消息插入的外键锁冲突，避免压缩期间出现的新提问被区间删除。
        locked = await conn.scalar(
            select(Conversation.id).where(Conversation.id == conv_id).with_for_update()
        )
        if locked is None or await conn.scalar(_last_user_stmt(conv_id)) != message_id:
            raise Rejected("会话已更新，请刷新后重试")
        removed = await conn.scalars(
            delete(Message)
            .where(Message.conversation_id == conv_id, Message.id >= message_id)
            .returning(Message.id)
        )
        new_id = await conn.scalar(
            insert(Message)
            .values(
                conversation_id=conv_id,
                role="user",
                content=content,
                rewritten_query=None,
            )
            .returning(Message.id)
        )
        # INSERT ... RETURNING 必然回一行；None 或非 int 只可能是驱动异常
        assert isinstance(new_id, int)
    # 只清理事务实际删除的消息，避免误删提交后其他请求新写的索引。
    await message_index.remove_messages(list(removed))
    await message_index.index_message(conv_id, new_id, "user", content)
    return new_id


async def delete_message(message_id: int) -> None:
    """删单条消息；用于重新生成后丢弃被覆盖的旧回答。"""
    async with begin_conn() as conn:
        await conn.execute(delete(Message).where(Message.id == message_id))
    await message_index.remove_message(message_id)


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
                Message.stopped,
            )
            .where(Message.conversation_id == conv_id)
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(result.fetchall())


async def list_messages_before(conv_id: str, before_id: int | None, limit: int) -> list[Row]:
    """向上翻页：取比 before_id 更早的 limit 条，仍按倒序返回。"""
    conditions = [Message.conversation_id == conv_id]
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
                Message.stopped,
            )
            .where(*conditions)
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(result.fetchall())

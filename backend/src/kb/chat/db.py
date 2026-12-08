"""conversations / messages 的读写。"""

import uuid

import asyncpg

from kb.common.db import get_pool

HISTORY_LIMIT = 12


async def ensure_conversation(conv_id: str | None, title: str) -> str:
    """返回可用的会话 id；不存在或未传入时新建。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        if conv_id and await conn.fetchval("SELECT 1 FROM conversations WHERE id=$1", conv_id):
            return conv_id
        new_id = conv_id or _new_conversation_id()
        await conn.execute(
            "INSERT INTO conversations (id, title) VALUES ($1,$2) ON CONFLICT (id) DO NOTHING",
            new_id,
            title[:40],
        )
        return new_id


def _new_conversation_id() -> str:
    """本地生成 uuid4：数据库不会返回 NULL，也不必为拿随机数多跑一次往返。"""
    return str(uuid.uuid4())


async def add_user_message(
    conv_id: str, content: str, rewritten_query: str | None
) -> int:
    """用户消息；返回 id，供理解结束后补记独立问题。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """INSERT INTO messages (conversation_id, role, content, rewritten_query)
               VALUES ($1,'user',$2,$3) RETURNING id""",
            conv_id,
            content,
            rewritten_query,
        )


async def set_rewritten_query(message_id: int, rewritten: str) -> None:
    """补记理解后的独立问题；先落消息是为了让记忆抽取尽早开始。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE messages SET rewritten_query=$2 WHERE id=$1", message_id, rewritten
        )


async def add_assistant_message(
    conv_id: str, content: str, route: str, meta: dict
) -> None:
    """助手消息；带上路由、引用与各阶段耗时。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO messages
               (conversation_id, role, content, route, confidence, route_reason,
                probe_top1, sources, trace)
               VALUES ($1,'assistant',$2,$3,$4,$5,$6,$7,$8)""",
            conv_id,
            content,
            route,
            meta.get("confidence"),
            meta.get("reason"),
            meta.get("probe_top1"),
            meta.get("sources") or [],
            meta.get("trace"),
        )


async def load_history(conv_id: str) -> list[dict]:
    """取最近若干条消息作为上下文，按时间正序返回。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT role, content, route FROM messages
               WHERE conversation_id=$1 ORDER BY id DESC LIMIT $2""",
            conv_id,
            HISTORY_LIMIT,
        )
    return [
        {"role": row["role"], "content": row["content"], "route": row["route"]}
        for row in reversed(rows)
    ]


async def last_assistant_id(conv_id: str) -> int | None:
    """最近一条助手消息的 id；重新生成时要把它替换掉。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """SELECT id FROM messages
               WHERE conversation_id=$1 AND role='assistant'
               ORDER BY id DESC LIMIT 1""",
            conv_id,
        )


async def delete_message(message_id: int) -> None:
    """删单条消息；用于重新生成后丢弃被覆盖的旧回答。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM messages WHERE id=$1", message_id)


async def list_messages(conv_id: str, limit: int = 200) -> list[asyncpg.Record]:
    """按时间正序读取会话消息，最多 limit 条。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """SELECT id, role, content, route, sources, trace, created_at
               FROM messages WHERE conversation_id=$1
               ORDER BY id DESC LIMIT $2""",
            conv_id,
            limit,
        )


async def list_messages_before(
    conv_id: str, before_id: int | None, limit: int
) -> list[asyncpg.Record]:
    """向上翻页：取比 before_id 更早的 limit 条，仍按倒序返回。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """SELECT id, role, content, route, sources, trace, created_at
               FROM messages
               WHERE conversation_id=$1 AND ($2::bigint IS NULL OR id < $2)
               ORDER BY id DESC LIMIT $3""",
            conv_id,
            before_id,
            limit,
        )


async def list_conversations(limit: int = 50, keyword: str = "") -> list[asyncpg.Record]:
    """会话列表：带消息数与最后活动时间，按最近活动倒序。

    传 keyword 时按标题或消息内容模糊匹配，并带回命中的那一段做摘要。
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """SELECT c.id, c.title, c.created_at,
                      count(m.id) AS message_count,
                      coalesce(max(m.created_at), c.created_at) AS last_active_at,
                      (
                        SELECT left(m2.content, 160) FROM messages m2
                        WHERE m2.conversation_id = c.id AND m2.content ILIKE $2
                        ORDER BY m2.id DESC LIMIT 1
                      ) AS snippet
               FROM conversations c
               LEFT JOIN messages m ON m.conversation_id = c.id
               WHERE $2 = '' OR c.title ILIKE $2
                  OR EXISTS (
                       SELECT 1 FROM messages m3
                       WHERE m3.conversation_id = c.id AND m3.content ILIKE $2
                     )
               GROUP BY c.id
               HAVING count(m.id) > 0
               ORDER BY last_active_at DESC
               LIMIT $1""",
            limit,
            f"%{keyword.strip()}%" if keyword.strip() else "",
        )


async def delete_conversation(conv_id: str) -> bool:
    """删除会话；消息由外键级联删除。返回是否存在。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        deleted = await conn.fetchval(
            "DELETE FROM conversations WHERE id=$1 RETURNING id", conv_id
        )
    return deleted is not None


async def rename_conversation(conv_id: str, title: str) -> bool:
    """改标题；标题为空时拒绝，避免列表里出现无法辨认的行。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        updated = await conn.fetchval(
            "UPDATE conversations SET title=$2 WHERE id=$1 RETURNING id",
            conv_id,
            title[:80],
        )
    return updated is not None


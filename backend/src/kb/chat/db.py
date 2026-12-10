"""conversations / messages 的读写。"""

import uuid

import asyncpg

from kb.common.db import get_pool

HISTORY_LIMIT = 100

# 累计用量只做加法：重新生成/删除消息不应改写已经发生的模型花费
_UPSERT_USAGE_SQL = """
INSERT INTO conversation_usage
  (conversation_id, input_tokens, output_tokens, cache_hit_tokens, cache_miss_tokens)
VALUES ($1,$2,$3,$4,$5)
ON CONFLICT (conversation_id) DO UPDATE SET
  input_tokens = conversation_usage.input_tokens + EXCLUDED.input_tokens,
  output_tokens = conversation_usage.output_tokens + EXCLUDED.output_tokens,
  cache_hit_tokens = conversation_usage.cache_hit_tokens + EXCLUDED.cache_hit_tokens,
  cache_miss_tokens = conversation_usage.cache_miss_tokens + EXCLUDED.cache_miss_tokens,
  updated_at = now()
"""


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


async def add_user_message(conv_id: str, content: str, rewritten_query: str | None) -> int:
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
    conv_id: str, content: str, route: str, meta: dict, usage: dict
) -> None:
    """助手消息与本轮用量同事务；消息写失败时不能把用量计入会话。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO messages
                   (conversation_id, role, content, route, confidence, route_reason,
                    probe_top1, sources, trace, latency_ms, usage)
                   VALUES ($1,'assistant',$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
                conv_id,
                content,
                route,
                meta.get("confidence"),
                meta.get("reason"),
                meta.get("probe_top1"),
                meta.get("sources") or [],
                meta.get("trace"),
                meta.get("latency_ms"),
                usage,
            )
            await conn.execute(
                _UPSERT_USAGE_SQL,
                conv_id,
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                usage.get("prompt_cache_hit_tokens", 0),
                usage.get("prompt_cache_miss_tokens", 0),
            )


async def add_memory_update(conv_id: str, update: str, snapshot: dict, seen: dict) -> None:
    """写入一条只给模型看的记忆差量，并推进已见版本。

    两者同事务：消息写失败时不能推进 seen，否则这条差量永久丢失；
    前端历史查询会过滤 role=system。
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO messages (conversation_id, role, content)
                   VALUES ($1,'system',$2)""",
                conv_id,
                update,
            )
            await conn.execute(
                "UPDATE conversations SET memory_snapshot=$2, memory_seen=$3 WHERE id=$1",
                conv_id,
                snapshot,
                seen,
            )


async def load_history(conv_id: str, after_id: int = 0) -> list[dict]:
    """取摘要之后的消息；system 上下文即使早于摘要也保留。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, role, content, route FROM messages
               WHERE conversation_id=$1 AND (id > $3 OR role='system')
               ORDER BY id DESC LIMIT $2""",
            conv_id,
            HISTORY_LIMIT,
            after_id,
        )
    return [
        {"id": row["id"], "role": row["role"], "content": row["content"], "route": row["route"]}
        for row in reversed(rows)
    ]


async def load_memory_state(conv_id: str) -> tuple[dict | None, dict | None]:
    """会话级长期记忆快照与已见版本；快照固定，后续只追加更新。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT memory_snapshot, memory_seen FROM conversations WHERE id=$1", conv_id
        )
    return (row["memory_snapshot"], row["memory_seen"]) if row else (None, None)


async def save_memory_state(conv_id: str, snapshot: dict, seen: dict) -> None:
    """首次保存快照与已见版本；快照写入后不再变化。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE conversations SET memory_snapshot=$2, memory_seen=$3 WHERE id=$1",
            conv_id,
            snapshot,
            seen,
        )


async def load_summary_state(conv_id: str) -> tuple[str, int]:
    """取会话滚动摘要与已摘要到的消息 id。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT summary, summary_upto FROM conversations WHERE id=$1", conv_id
        )
    if not row:
        return "", 0
    return (row["summary"] or "", int(row["summary_upto"] or 0))


async def save_summary_state(conv_id: str, summary: str, upto: int) -> None:
    """保存滚动摘要；upto 是已经纳入摘要的最后一条消息 id。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE conversations SET summary=$2, summary_upto=$3 WHERE id=$1",
            conv_id,
            summary,
            upto,
        )


async def load_retained_messages(conv_id: str, upto: int) -> list[asyncpg.Record]:
    """摘要之后仍在上下文里的消息；早于摘要的 system 记忆更新也会保留。

    与 load_history 的取数范围一致，自动压缩判断和用量展示共用这一份口径。
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, role, content FROM messages
               WHERE conversation_id=$1 AND (id > $2 OR role='system')
               ORDER BY id DESC LIMIT $3""",
            conv_id,
            upto,
            HISTORY_LIMIT,
        )
    return list(reversed(rows))


async def load_usage_context(conv_id: str) -> tuple[str, list[str]] | None:
    """取摘要与保留上下文的正文；会话不存在返回 None。

    一条 SQL 完成，保证摘要水位和消息列表来自同一快照。
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT c.summary,
                      COALESCE(array_agg(m.content ORDER BY m.id)
                               FILTER (WHERE m.content IS NOT NULL), '{}'::text[]) AS contents
                 FROM conversations c
                 LEFT JOIN LATERAL (
                   SELECT id, content FROM messages
                    WHERE conversation_id = c.id
                      AND (id > COALESCE(c.summary_upto, 0) OR role = 'system')
                    ORDER BY id DESC
                    LIMIT $2
                 ) m ON true
                WHERE c.id = $1
                GROUP BY c.id, c.summary""",
            conv_id,
            HISTORY_LIMIT,
        )
    if row is None:
        return None
    return row["summary"] or "", list(row["contents"] or [])


async def load_usage(conv_id: str) -> dict | None:
    """会话累计用量；没有记录时返回 None，由调用方补 0。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT input_tokens, output_tokens, cache_hit_tokens, cache_miss_tokens
               FROM conversation_usage WHERE conversation_id=$1""",
            conv_id,
        )
    return dict(row) if row else None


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
            """SELECT id, role, content, route, sources, trace, latency_ms, created_at
               FROM messages WHERE conversation_id=$1 AND role <> 'system'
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
            """SELECT id, role, content, route, sources, trace, latency_ms, created_at
               FROM messages
               WHERE conversation_id=$1 AND role <> 'system'
                 AND ($2::bigint IS NULL OR id < $2)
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
                      count(m.id) FILTER (WHERE m.role <> 'system') AS message_count,
                      coalesce(max(m.created_at), c.created_at) AS last_active_at,
                      (
                        SELECT left(m2.content, 160) FROM messages m2
                        WHERE m2.conversation_id = c.id AND m2.role <> 'system'
                          AND m2.content ILIKE $2
                        ORDER BY m2.id DESC LIMIT 1
                      ) AS snippet
               FROM conversations c
               LEFT JOIN messages m ON m.conversation_id = c.id
               WHERE $2 = '' OR c.title ILIKE $2
                  OR EXISTS (
                       SELECT 1 FROM messages m3
                       WHERE m3.conversation_id = c.id AND m3.role <> 'system'
                         AND m3.content ILIKE $2
                     )
               GROUP BY c.id
               HAVING count(m.id) FILTER (WHERE m.role <> 'system') > 0
               ORDER BY last_active_at DESC
               LIMIT $1""",
            limit,
            _like_pattern(keyword),
        )


def _like_pattern(keyword: str) -> str:
    """把用户输入转成 ILIKE 字面量；空关键词返回空串，保持"不过滤"语义。

    先转义再包通配符，否则输入 % / _ 会被当成通配符，搜索框里敲 100%_ 会匹配所有会话。
    """
    keyword = keyword.strip()
    if not keyword:
        return ""
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def delete_conversation(conv_id: str) -> bool:
    """删除会话；消息由外键级联删除。返回是否存在。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        deleted = await conn.fetchval("DELETE FROM conversations WHERE id=$1 RETURNING id", conv_id)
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

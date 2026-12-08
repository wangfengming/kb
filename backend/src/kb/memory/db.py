"""memories 的读写与向量召回。"""

from __future__ import annotations

import asyncpg

from kb.common.db import get_pool
from kb.common.utils.pgvector import vector_literal

COLUMNS = """id::text AS id, kind, content, is_pinned, use_count,
       last_used_at, source_conversation_id::text AS source_conversation_id,
       created_at, updated_at"""


async def list_all(limit: int) -> list[asyncpg.Record]:
    """全部记忆：置顶优先，再按最近使用/创建排序。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            f"""SELECT {COLUMNS} FROM memories
                ORDER BY is_pinned DESC, coalesce(last_used_at, created_at) DESC
                LIMIT $1""",
            limit,
        )


async def recall(vector: list[float] | None, limit: int) -> list[asyncpg.Record]:
    """按问题向量召回；没有向量时退回最近使用的那几条。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        if vector is None:
            return await conn.fetch(
                f"""SELECT {COLUMNS} FROM memories
                    ORDER BY is_pinned DESC, coalesce(last_used_at, created_at) DESC
                    LIMIT $1""",
                limit,
            )
        return await conn.fetch(
            f"""SELECT {COLUMNS} FROM memories
                WHERE is_pinned OR embedding IS NOT NULL
                ORDER BY is_pinned DESC, embedding <=> $1::halfvec
                LIMIT $2""",
            vector_literal(vector),
            limit,
        )


async def similar(vector: list[float], limit: int) -> list[asyncpg.Record]:
    """只按向量距离取相近记忆，用于抽取时判断重复与冲突。

    不能复用 recall 的置顶优先排序：置顶的无关记忆会占满候选位，
    真正需要更新的那条反而进不了上下文。
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            f"""SELECT {COLUMNS} FROM memories
                WHERE embedding IS NOT NULL
                ORDER BY embedding <=> $1::halfvec
                LIMIT $2""",
            vector_literal(vector),
            limit,
        )


async def list_by_kind(kind: str, limit: int) -> list[asyncpg.Record]:
    """按类型取记忆；画像类身份要常驻注入，不能只靠向量召回。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            f"""SELECT {COLUMNS} FROM memories
                WHERE kind=$1
                ORDER BY is_pinned DESC, coalesce(last_used_at, created_at) DESC
                LIMIT $2""",
            kind,
            limit,
        )


async def list_unembedded(limit: int) -> list[asyncpg.Record]:
    """取没有向量的记忆：向量恢复后它们也不会自动回到向量召回，靠时间兜底。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            f"""SELECT {COLUMNS} FROM memories
                WHERE embedding IS NULL
                ORDER BY coalesce(last_used_at, created_at) DESC
                LIMIT $1""",
            limit,
        )


async def insert(
    kind: str,
    content: str,
    vector: list[float] | None,
    source_conversation_id: str | None,
    is_pinned: bool = False,
) -> asyncpg.Record:
    """写入一条记忆并返回它。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            f"""INSERT INTO memories
                (kind, content, embedding, source_conversation_id, is_pinned)
                VALUES ($1, $2, $3::halfvec, $4, $5)
                RETURNING {COLUMNS}""",
            kind,
            content,
            vector_literal(vector) if vector else None,
            source_conversation_id,
            is_pinned,
        )


async def update(
    memory_id: str,
    content: str | None,
    vector: list[float] | None,
    is_pinned: bool | None,
    kind: str | None = None,
) -> asyncpg.Record | None:
    """局部更新；content 与 vector 必须同时给，保证正文与向量一致。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            f"""UPDATE memories
                SET content = COALESCE($2, content),
                    embedding = CASE WHEN $3::text IS NULL THEN embedding
                                     ELSE $3::halfvec END,
                    is_pinned = COALESCE($4, is_pinned),
                    kind = COALESCE($5, kind),
                    updated_at = now()
                WHERE id=$1
                RETURNING {COLUMNS}""",
            memory_id,
            content,
            vector_literal(vector) if vector else None,
            is_pinned,
            kind,
        )


async def delete(memory_id: str) -> bool:
    """删除一条记忆；返回是否存在。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        deleted = await conn.fetchval("DELETE FROM memories WHERE id=$1 RETURNING id", memory_id)
    return deleted is not None


async def touch(ids: list[str]) -> None:
    """记录本轮用过哪些记忆，用于淘汰不常用的条目。"""
    if not ids:
        return
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE memories
               SET use_count = use_count + 1, last_used_at = now()
               WHERE id = ANY($1::uuid[])""",
            ids,
        )


async def prune(max_items: int) -> int:
    """超出上限时删掉最久未用的非置顶记忆，返回删除条数。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """WITH removed AS (
                 DELETE FROM memories WHERE id IN (
                   SELECT id FROM memories
                   WHERE NOT is_pinned
                   ORDER BY coalesce(last_used_at, created_at) DESC
                   OFFSET $1
                 )
                 RETURNING 1
               )
               SELECT count(*) FROM removed""",
            max_items,
        )

"""memories 的读写与向量召回：CRUD、向量距离与清理都走 ORM。"""

from __future__ import annotations

from sqlalchemy import delete as sa_delete
from sqlalchemy import func, or_, select
from sqlalchemy import insert as sa_insert
from sqlalchemy import update as sa_update
from sqlalchemy.engine import Row

from kb.common.db import begin_conn, get_conn
from kb.memory.models import Memory
from kb.memory.utils import MemoryOrigin

# id 用 UUID(as_uuid=False) 映射，Python 侧直接是 str
RETURNING = (
    Memory.id,
    Memory.kind,
    Memory.content,
    Memory.origin,
    Memory.is_pinned,
    Memory.use_count,
    Memory.last_used_at,
    Memory.source_conversation_id,
    Memory.created_at,
    Memory.updated_at,
)

_RECENT_ORDER = (
    Memory.is_pinned.desc(),
    func.coalesce(Memory.last_used_at, Memory.created_at).desc(),
)


async def list_all(limit: int) -> list[Row]:
    """全部记忆：置顶优先，再按最近使用/创建排序。"""
    async with get_conn() as conn:
        result = await conn.execute(select(*RETURNING).order_by(*_RECENT_ORDER).limit(limit))
        return list(result.fetchall())


async def list_by_ids(ids: list[str]) -> list[Row]:
    """按 id 批量取记忆当前值；顺序不保证，调用方自己排。"""
    if not ids:
        return []
    async with get_conn() as conn:
        result = await conn.execute(select(*RETURNING).where(Memory.id.in_(ids)))
        return list(result.fetchall())


async def recall(vector: list[float] | None, limit: int) -> list[Row]:
    """按问题向量召回；没有向量时退回最近使用的那几条。"""
    async with get_conn() as conn:
        if vector is None:
            result = await conn.execute(select(*RETURNING).order_by(*_RECENT_ORDER).limit(limit))
            return list(result.fetchall())
        result = await conn.execute(
            select(*RETURNING)
            .where(or_(Memory.is_pinned, Memory.embedding.is_not(None)))
            .order_by(Memory.is_pinned.desc(), Memory.embedding.cosine_distance(vector))
            .limit(limit)
        )
        return list(result.fetchall())


async def similar(vector: list[float], limit: int) -> list[Row]:
    """只按向量距离取相近记忆，用于抽取时判断重复与冲突。

    不能复用 recall 的置顶优先排序：置顶的无关记忆会占满候选位，
    真正需要更新的那条反而进不了上下文。
    """
    async with get_conn() as conn:
        result = await conn.execute(
            select(*RETURNING)
            .where(Memory.embedding.is_not(None))
            .order_by(Memory.embedding.cosine_distance(vector))
            .limit(limit)
        )
        return list(result.fetchall())


async def list_by_kind(kind: str, limit: int) -> list[Row]:
    """按类型取记忆；画像类身份要常驻注入，不能只靠向量召回。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(*RETURNING).where(Memory.kind == kind).order_by(*_RECENT_ORDER).limit(limit)
        )
        return list(result.fetchall())


async def list_unembedded(limit: int) -> list[Row]:
    """取没有向量的记忆：向量恢复后它们也不会自动回到向量召回，靠时间兜底。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(*RETURNING)
            .where(Memory.embedding.is_(None))
            .order_by(func.coalesce(Memory.last_used_at, Memory.created_at).desc())
            .limit(limit)
        )
        return list(result.fetchall())


async def insert(
    *,
    kind: str,
    content: str,
    vector: list[float] | None,
    origin: MemoryOrigin,
    source_conversation_id: str | None = None,
    is_pinned: bool = False,
) -> Row:
    """写入一条记忆并返回它。来源与来源会话分开传：会话删除只影响后者。"""
    async with begin_conn() as conn:
        result = await conn.execute(
            sa_insert(Memory)
            .values(
                kind=kind,
                content=content,
                # 对齐原语义：向量缺失（None）时写 NULL，靠时间排序兜底
                embedding=vector or None,
                origin=origin,
                source_conversation_id=source_conversation_id,
                is_pinned=is_pinned,
            )
            .returning(*RETURNING)
        )
        return result.one()


async def update(
    *,
    memory_id: str,
    content: str | None,
    vector: list[float] | None,
    is_pinned: bool | None,
    kind: str | None = None,
    origin: MemoryOrigin | None = None,
) -> Row | None:
    """局部更新；content 与 vector 必须同时给，保证正文与向量一致。

    origin 跟着正文一起写：标识记的是最近一次写入来源，只改置顶/类型时不传。
    """
    values: dict = {"updated_at": func.now()}
    if content is not None:
        values["content"] = content
    if vector is not None:
        values["embedding"] = vector
    if is_pinned is not None:
        values["is_pinned"] = is_pinned
    if kind is not None:
        values["kind"] = kind
    if origin is not None:
        values["origin"] = origin
    async with begin_conn() as conn:
        result = await conn.execute(
            sa_update(Memory).where(Memory.id == memory_id).values(**values).returning(*RETURNING)
        )
        return result.one_or_none()


async def delete(memory_id: str) -> bool:
    """删除一条记忆；返回是否存在。"""
    async with begin_conn() as conn:
        deleted = await conn.execute(
            sa_delete(Memory).where(Memory.id == memory_id).returning(Memory.id)
        )
        return deleted.scalar_one_or_none() is not None


async def touch(ids: list[str]) -> None:
    """记录本轮用过哪些记忆，用于淘汰不常用的条目。"""
    if not ids:
        return
    async with begin_conn() as conn:
        await conn.execute(
            sa_update(Memory)
            .where(Memory.id.in_(ids))
            .values(use_count=Memory.use_count + 1, last_used_at=func.now())
        )


async def prune(max_items: int) -> int:
    """超出上限时删掉最久未用的非置顶记忆，返回删除条数。"""
    async with begin_conn() as conn:
        excess = (
            select(Memory.id)
            .where(Memory.is_pinned.is_(False))
            .order_by(func.coalesce(Memory.last_used_at, Memory.created_at).desc())
            .offset(max_items)
        )
        removed = await conn.execute(
            sa_delete(Memory).where(Memory.id.in_(excess)).returning(Memory.id)
        )
        return len(removed.fetchall())

"""documents / chunks 的读写；关键词索引由 service 层在提交后同步。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, any_, bindparam, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from kb.common.db import begin_conn, get_conn
from kb.common.utils.chunking import Chunk
from kb.documents.models import Chunk as ChunkModel
from kb.documents.models import Document

_VIEW = (
    Document.id,
    Document.name,
    Document.mime,
    Document.size_bytes,
    Document.status,
    Document.progress,
    Document.error,
    Document.page_count,
    Document.ocr_pages,
    Document.embedding_model,
    Document.embedding_dim,
    # 版本号给任务去重与状态写入做条件，视图层不暴露
    Document.version,
    Document.created_at,
    Document.updated_at,
)


def _doc_scope(doc_ids: list[str]) -> ColumnElement[bool]:
    """限定文档的过滤条件；值随表达式绑定，调用方不必再传参数。"""
    return Document.id == any_(bindparam("doc_ids", doc_ids, type_=ARRAY(UUID(as_uuid=False))))


async def list_documents() -> list[Row]:
    """按创建时间倒序列出最近文档。"""
    async with get_conn() as conn:
        result = await conn.execute(select(*_VIEW).order_by(Document.created_at.desc()).limit(200))
        return list(result.fetchall())


async def find_document(doc_id: str) -> Row | None:
    """按 id 取文档。"""
    async with get_conn() as conn:
        result = await conn.execute(select(*_VIEW).where(Document.id == doc_id))
        return result.one_or_none()


async def load_for_ingest(doc_id: str) -> Row | None:
    """worker 需要的字段：文件位置、类型、版本。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(
                Document.id,
                Document.name,
                Document.mime,
                Document.storage_key,
                Document.version,
            ).where(Document.id == doc_id)
        )
        return result.one_or_none()


async def load_original(doc_id: str) -> Row | None:
    """原文件的位置与展示信息；不存在返回 None。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(Document.storage_key, Document.name, Document.mime).where(Document.id == doc_id)
        )
        return result.one_or_none()


async def find_by_hash(content_hash: str) -> Row | None:
    """按内容 hash 去重查询。"""
    async with get_conn() as conn:
        result = await conn.execute(select(*_VIEW).where(Document.content_hash == content_hash))
        return result.one_or_none()


async def list_ready_by_hashes(content_hashes: list[str]) -> list[Row]:
    """按内容标识限定语料，只返回已经可以检索的文档。"""
    stmt = select(Document.id, Document.name, Document.content_hash).where(
        Document.content_hash.in_(content_hashes), Document.status == "ready"
    )
    async with get_conn() as conn:
        return list((await conn.execute(stmt)).fetchall())


async def find_markdown_by_name(name: str, doc_ids: list[str] | None) -> Row | None:
    """按名称片段找 ready 文档的正文；显式空 doc_ids 直接返回 None。"""
    if doc_ids is not None and not doc_ids:
        return None
    needle = name.strip()
    if not needle:
        return None
    # strpos 与 position(... in ...) 同义，也不受 LIKE 通配符影响。
    stmt = (
        select(Document.id, Document.name, Document.markdown)
        .where(Document.status == "ready", Document.markdown.is_not(None))
        .where(func.strpos(func.lower(Document.name), func.lower(needle)) > 0)
        .order_by(func.char_length(Document.name), Document.created_at.desc())
        .limit(1)
    )
    if doc_ids is not None:
        stmt = stmt.where(_doc_scope(doc_ids))
    async with get_conn() as conn:
        return (await conn.execute(stmt)).first()


async def list_ready_names(doc_ids: list[str] | None) -> list[str]:
    """列出可整篇读取的文档名，供工具没匹配到时提示模型。"""
    stmt = (
        select(Document.name)
        .where(Document.status == "ready", Document.markdown.is_not(None))
        .order_by(Document.created_at.desc())
        .limit(10)
    )
    if doc_ids is not None:
        stmt = stmt.where(_doc_scope(doc_ids))
    async with get_conn() as conn:
        rows = (await conn.execute(stmt)).fetchall()
    return [str(row.name) for row in rows]


async def insert_document(
    doc_id: str,
    name: str,
    mime: str,
    size_bytes: int,
    storage_key: str,
    content_hash: str,
    embedding_model: str,
    embedding_dim: int,
) -> Row:
    """插入待解析记录并返回该行。"""
    async with begin_conn() as conn:
        result = await conn.execute(
            insert(Document)
            .values(
                id=doc_id,
                name=name,
                mime=mime,
                size_bytes=size_bytes,
                storage_key=storage_key,
                content_hash=content_hash,
                status="pending",
                embedding_model=embedding_model,
                embedding_dim=embedding_dim,
            )
            .returning(*_VIEW)
        )
        return result.one()


async def delete_document(doc_id: str) -> str | None:
    """删除文档并返回 storage_key；不存在返回 None。切片由外键级联删除。"""
    async with begin_conn() as conn:
        row = (
            await conn.execute(
                select(Document.storage_key).where(Document.id == doc_id).with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        await conn.execute(delete(Document).where(Document.id == doc_id))
    return str(row.storage_key)


async def bump_version(doc_id: str, expected: int | None = None) -> Row | None:
    """重置为 pending 并加版本号，旧任务的结果会被丢弃。

    expected 非空时做 compare-and-swap：并发重跑只有一个请求能加版本，
    另一个拿不到行，避免同一文档瞬间入队两个任务。
    """
    async with begin_conn() as conn:
        statement = update(Document).where(Document.id == doc_id)
        if expected is not None:
            statement = statement.where(Document.version == expected)
        result = await conn.execute(
            statement.values(
                status="pending",
                progress=0,
                error=None,
                version=Document.version + 1,
                updated_at=func.now(),
            ).returning(*_VIEW)
        )
        return result.one_or_none()


async def set_status(
    doc_id: str, version: int, status: str, progress: int, error: str | None = None
) -> None:
    """推进状态机；版本不匹配说明任务已过期，直接不写。"""
    async with begin_conn() as conn:
        await conn.execute(
            update(Document)
            .where(Document.id == doc_id, Document.version == version)
            .values(status=status, progress=progress, error=error, updated_at=func.now())
        )


async def list_stale_documents(older_than_s: int) -> list[Row]:
    """列出停在中间态、且一段时间没有推进的文档；供 worker 对账。"""
    cutoff = datetime.now(UTC) - timedelta(seconds=older_than_s)
    async with get_conn() as conn:
        result = await conn.execute(
            select(Document.id, Document.name, Document.status, Document.version).where(
                Document.status.in_(("pending", "parsing", "chunking", "embedding")),
                Document.updated_at < cutoff,
            )
        )
        return list(result.fetchall())


async def load_version(doc_id: str) -> int | None:
    """读取当前版本号，用于判断任务是否已过期。"""
    async with get_conn() as conn:
        return await conn.scalar(select(Document.version).where(Document.id == doc_id))


async def replace_chunks(
    doc_id: str,
    version: int,
    chunks: list[Chunk],
    vectors: list[list[float]],
    page_count: int | None,
    ocr_pages: int,
    markdown: str,
) -> list[tuple[int, str]] | None:
    """事务内替换切片、写入正文并把状态置 ready。

    返回 (chunk_id, text) 供调用方在提交后同步关键词索引；版本过期返回 None 且不改动。
    """
    async with begin_conn() as conn:
        current = await conn.scalar(
            select(Document.version).where(Document.id == doc_id).with_for_update()
        )
        if current != version:
            return None
        await conn.execute(delete(ChunkModel).where(ChunkModel.doc_id == doc_id))
        indexed = await _insert_chunks(conn, doc_id, chunks, vectors)
        await conn.execute(
            update(Document)
            .where(Document.id == doc_id)
            .values(
                status="ready",
                progress=100,
                error=None,
                page_count=page_count,
                ocr_pages=ocr_pages,
                markdown=markdown,
                updated_at=func.now(),
            )
        )
    return indexed


async def load_content(doc_id: str) -> dict | None:
    """详情页正文数据；文档不存在返回 None，未解析完时 markdown 为 None。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(Document.markdown, Document.page_count, Document.status).where(
                Document.id == doc_id
            )
        )
        row = result.one_or_none()
    return (
        None
        if row is None
        else {"markdown": row.markdown, "page_count": row.page_count, "status": row.status}
    )


async def _insert_chunks(
    conn: AsyncConnection, doc_id: str, chunks: list[Chunk], vectors: list[list[float]]
) -> list[tuple[int, str]]:
    """写入切片并返回 (chunk_id, text)，供提交后写 ES 索引。"""
    await conn.execute(
        insert(ChunkModel),
        [
            {
                "doc_id": doc_id,
                "ord": chunk.ord,
                "page": chunk.page,
                "heading_path": chunk.heading_path,
                "text": chunk.text,
                "parent_text": chunk.parent_text,
                "token_count": len(chunk.text),
                "ocr": chunk.ocr,
                "embedding": vector,
            }
            for chunk, vector in zip(chunks, vectors, strict=True)
        ],
    )
    ordered = sorted(chunks, key=lambda chunk: chunk.ord)
    result = await conn.execute(
        select(ChunkModel.id, ChunkModel.ord)
        .where(ChunkModel.doc_id == doc_id)
        .order_by(ChunkModel.ord)
    )
    rows = result.fetchall()
    return [(row.id, chunk.text) for row, chunk in zip(rows, ordered, strict=True)]


async def list_chunks(doc_id: str, limit: int, offset: int) -> list[Row]:
    """按顺序分页读取切片（调试用）。"""
    async with get_conn() as conn:
        result = await conn.execute(
            select(
                ChunkModel.ord,
                ChunkModel.page,
                ChunkModel.heading_path,
                ChunkModel.text,
                ChunkModel.ocr,
            )
            .where(ChunkModel.doc_id == doc_id)
            .order_by(ChunkModel.ord)
            .limit(limit)
            .offset(offset)
        )
        return list(result.fetchall())

"""documents / chunks 的读写。"""

import asyncpg

from kb.common.db import Conn, get_pool
from kb.common.service import search_index
from kb.common.utils.chunking import Chunk
from kb.common.utils.pgvector import vector_literal

DOCUMENT_COLUMNS = """
id, name, mime, size_bytes, status, progress, error, page_count, ocr_pages,
embedding_model, embedding_dim, created_at, updated_at
"""


async def list_documents() -> list[asyncpg.Record]:
    """按创建时间倒序列出最近文档。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            f"SELECT {DOCUMENT_COLUMNS} FROM documents ORDER BY created_at DESC LIMIT 200"
        )


async def find_document(doc_id: str) -> asyncpg.Record | None:
    """按 id 取文档。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE id=$1", doc_id)


async def load_for_ingest(doc_id: str) -> asyncpg.Record | None:
    """worker 需要的字段：文件位置、类型、版本。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT id, name, mime, storage_key, version FROM documents WHERE id=$1",
            doc_id,
        )


async def find_by_hash(content_hash: str) -> asyncpg.Record | None:
    """按内容 hash 去重查询。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE content_hash=$1", content_hash
        )


async def insert_document(
    doc_id: str,
    name: str,
    mime: str,
    size_bytes: int,
    storage_key: str,
    content_hash: str,
    embedding_model: str,
    embedding_dim: int,
) -> asyncpg.Record:
    """插入待解析记录并返回该行。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            f"""INSERT INTO documents
                (id, name, mime, size_bytes, storage_key, content_hash, status,
                 embedding_model, embedding_dim)
                VALUES ($1,$2,$3,$4,$5,$6,'pending',$7,$8)
                RETURNING {DOCUMENT_COLUMNS}""",
            doc_id,
            name,
            mime,
            size_bytes,
            storage_key,
            content_hash,
            embedding_model,
            embedding_dim,
        )


async def delete_document(doc_id: str) -> str | None:
    """删除文档并返回 storage_key；不存在返回 None。切片由外键级联删除。"""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        # 行锁：并发删除时只有一个事务能撤销统计，另一个拿到空行直接返回
        row = await conn.fetchrow(
            "SELECT storage_key FROM documents WHERE id=$1 FOR UPDATE", doc_id
        )
        if row is None:
            return None
        # 级联删除会先带走 chunk_terms，df 必须在删文档前撤销
        await search_index.remove_doc_terms(conn, doc_id)
        await conn.execute("DELETE FROM documents WHERE id=$1", doc_id)
    return row["storage_key"]


async def bump_version(doc_id: str) -> asyncpg.Record | None:
    """重置为 pending 并加版本号，旧任务的结果会被丢弃。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            f"""UPDATE documents
                SET status='pending', progress=0, error=NULL, version=version+1,
                    updated_at=now()
                WHERE id=$1 RETURNING {DOCUMENT_COLUMNS}""",
            doc_id,
        )


async def set_status(
    doc_id: str, status: str, progress: int, error: str | None = None
) -> None:
    """推进状态机。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE documents SET status=$2, progress=$3, error=$4, updated_at=now() WHERE id=$1",
            doc_id,
            status,
            progress,
            error,
        )


async def load_version(doc_id: str) -> int | None:
    """读取当前版本号，用于判断任务是否已过期。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT version FROM documents WHERE id=$1", doc_id)


async def replace_chunks(
    doc_id: str,
    version: int,
    chunks: list[Chunk],
    vectors: list[list[float]],
    page_count: int | None,
    ocr_pages: int,
    markdown: str,
) -> bool:
    """事务内替换切片、写入正文并把状态置 ready；版本过期返回 False 且不改动。"""
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        # 行锁把同一文档的重复入库串行化：后一个事务会先撤销前一个已写入的统计
        current = await conn.fetchval(
            "SELECT version FROM documents WHERE id=$1 FOR UPDATE", doc_id
        )
        if current != version:
            return False
        # 旧切片的词项与统计贡献先撤销，再写新切片
        await search_index.remove_doc_terms(conn, doc_id)
        await conn.execute("DELETE FROM chunks WHERE doc_id=$1", doc_id)
        await _insert_chunks(conn, doc_id, chunks, vectors)
        await conn.execute(
            """UPDATE documents
               SET status='ready', progress=100, error=NULL,
                   page_count=$2, ocr_pages=$3, markdown=$4, updated_at=now()
               WHERE id=$1""",
            doc_id,
            page_count,
            ocr_pages,
            markdown,
        )
    return True


async def load_content(doc_id: str) -> dict | None:
    """详情页正文数据；文档不存在返回 None，未解析完时 markdown 为 None。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT markdown, page_count, status FROM documents WHERE id=$1", doc_id
        )
    return None if row is None else dict(row)


async def _insert_chunks(
    conn: Conn,
    doc_id: str,
    chunks: list[Chunk],
    vectors: list[list[float]],
) -> None:
    await conn.executemany(
        """INSERT INTO chunks
           (doc_id, ord, page, heading_path, text, parent_text, token_count, ocr, embedding)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::halfvec)""",
        [
            (
                doc_id,
                chunk.ord,
                chunk.page,
                chunk.heading_path,
                chunk.text,
                chunk.parent_text,
                len(chunk.text),
                chunk.ocr,
                vector_literal(vector),
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ],
    )
    ordered = sorted(chunks, key=lambda chunk: chunk.ord)
    rows = await conn.fetch("SELECT id, ord FROM chunks WHERE doc_id=$1 ORDER BY ord", doc_id)
    await search_index.index_chunks(
        conn, [(row["id"], chunk.text) for row, chunk in zip(rows, ordered, strict=True)]
    )


async def list_chunks(doc_id: str, limit: int, offset: int) -> list[asyncpg.Record]:
    """按顺序分页读取切片（调试用）。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """SELECT ord, page, heading_path, text, ocr FROM chunks
               WHERE doc_id=$1 ORDER BY ord LIMIT $2 OFFSET $3""",
            doc_id,
            limit,
            offset,
        )


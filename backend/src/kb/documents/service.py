"""文档领域：上传登记、查询、删除、重试与异步入库。"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from arq.connections import ArqRedis
from sqlalchemy.engine import Row

from kb import observability, providers
from kb.common.config import settings
from kb.common.errors import NotFound, Rejected
from kb.common.utils.chunking import Chunk, build_chunks
from kb.common.utils.parsing import (
    ParsedDoc,
    ParseError,
    blocks_to_markdown,
    count_pages,
    parse_document,
)
from kb.common.utils.storage import storage
from kb.documents import db
from kb.retrieval import es_index

log = logging.getLogger(__name__)
EMBED_CONCURRENCY = 8
ALLOWED_SUFFIX = {".pdf", ".docx", ".pptx", ".xlsx", ".xlsm"}
MAX_PAGES_SUFFIX = {".pdf": settings.max_pdf_pages, ".pptx": settings.max_pptx_slides}


@dataclass
class DocumentView:
    """给接口层用的文档视图。"""

    id: str
    name: str
    mime: str | None
    size_bytes: int
    status: str
    progress: int
    error: str | None
    page_count: int | None
    ocr_pages: int
    embedding_model: str
    embedding_dim: int
    created_at: datetime
    updated_at: datetime


def to_view(row: Row) -> DocumentView:
    """数据库行 → 视图，隔离列结构。"""
    return DocumentView(
        id=str(row.id),
        name=row.name,
        mime=row.mime,
        size_bytes=row.size_bytes,
        status=row.status,
        progress=row.progress,
        error=row.error,
        page_count=row.page_count,
        ocr_pages=row.ocr_pages,
        embedding_model=row.embedding_model,
        embedding_dim=row.embedding_dim,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def list_documents() -> list[DocumentView]:
    """最近的文档列表。"""
    return [to_view(row) for row in await db.list_documents()]


async def get_document(doc_id: str) -> DocumentView:
    """按 id 取文档，不存在抛 NotFound。"""
    row = await db.find_document(doc_id)
    if row is None:
        raise NotFound("文档不存在")
    return to_view(row)


async def delete_document(doc_id: str) -> None:
    """删除数据库记录与磁盘文件；切片由外键级联删除。"""
    storage_key = await db.delete_document(doc_id)
    if storage_key is None:
        raise NotFound("文档不存在")
    storage.delete(storage_key)
    # PG 删除已提交，清理索引失败只记录：残留条目回表时被过滤，启动对账会重建。
    # 报成 500 会让用户以为删除失败，但数据已经删了
    try:
        await es_index.remove_document(doc_id)
    except Exception as exc:  # noqa: BLE001 - 删库不可回滚，只能记录后由对账清理
        log.warning("清理关键词索引失败 doc_id=%s：%s", doc_id, exc)


async def reprocess_document(redis: ArqRedis, doc_id: str) -> DocumentView:
    """失败重试：版本号 +1 后重新入队。"""
    row = await db.bump_version(doc_id)
    if row is None:
        raise NotFound("文档不存在")
    await redis.enqueue_job("ingest_document", doc_id)
    return to_view(row)


async def list_chunks(doc_id: str, limit: int, offset: int) -> list[dict]:
    """分页读取切片（调试用）。"""
    rows = await db.list_chunks(doc_id, min(limit, 100), offset)
    # SQLAlchemy 2.x 的 Row 迭代产出的是列值，不是键值对；要取映射必须用 _mapping
    return [dict(row._mapping) for row in rows]


async def get_content(doc_id: str) -> dict:
    """文档正文：解析产出的 markdown，供详情页按原结构展示。"""
    row = await db.load_content(doc_id)
    if row is None:
        raise NotFound("文档不存在")
    return row


async def create_from_upload(
    redis: ArqRedis,
    stream: AsyncIterator[bytes],
    name: str,
    content_type: str | None,
    declared_bytes: int | None,
) -> tuple[DocumentView, bool]:
    """流式落盘并登记文档；返回 (视图, 是否重复)。"""
    suffix = check_suffix(name)
    check_declared_size(declared_bytes)
    temp_path, size_bytes = await _write_temp(stream)
    try:
        pages = count_pages(temp_path, suffix)
        _check_pages(pages, suffix)
        content_hash = storage.digest(temp_path)
        existing = await db.find_by_hash(content_hash)
        if existing is not None:
            return to_view(existing), True
        view = await _register(
            redis, temp_path, name, content_type, content_hash, suffix, size_bytes
        )
        return view, False
    finally:
        temp_path.unlink(missing_ok=True)


def check_suffix(name: str) -> str:
    """校验扩展名；.xls 单独提示转存。"""
    suffix = Path(name).suffix.lower()
    if suffix == ".xls":
        raise Rejected("请另存为 .xlsx 后上传", 415)
    if suffix not in ALLOWED_SUFFIX:
        raise Rejected(f"不支持的文件类型：{suffix or '未知'}", 415)
    return suffix


def check_declared_size(declared: int | None) -> None:
    """Content-Length 预检，避免白传大文件。"""
    if declared is not None and declared > settings.max_file_bytes + 65536:
        raise Rejected(_too_large_message(), 413)


def _check_pages(pages: int | None, suffix: str) -> None:
    limit = MAX_PAGES_SUFFIX.get(suffix)
    if pages is not None and limit is not None and pages > limit:
        raise Rejected(f"超过 {limit} 页", 413)


def _too_large_message() -> str:
    return f"文件超过 {settings.max_file_bytes // 1024 // 1024} MB"


# 临时文件的写入与清理都留在事件循环里：单块 ≤1MB 的写、单次 unlink 是微秒级，
# 而失败清理必须无条件执行——改成 await 会在二次取消时被跳过，反而漏掉临时文件
async def _write_temp(stream: AsyncIterator[bytes]) -> tuple[Path, int]:
    """分块写临时文件，超限即停；失败分支自己清理。"""
    temp_dir = settings.data_dir / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(delete=False, dir=temp_dir)
    total = 0
    try:
        with handle:
            async for block in stream:
                total += len(block)
                if total > settings.max_file_bytes:
                    raise Rejected(_too_large_message(), 413)
                handle.write(block)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)  # noqa: ASYNC240
        raise
    if total == 0:
        Path(handle.name).unlink(missing_ok=True)  # noqa: ASYNC240
        raise Rejected("空文件")
    return Path(handle.name), total


async def _register(
    redis: ArqRedis,
    temp_path: Path,
    name: str,
    content_type: str | None,
    content_hash: str,
    suffix: str,
    size_bytes: int,
) -> DocumentView:
    if await redis.zcard("arq:queue") >= settings.max_queued_tasks:
        raise Rejected("解析队列已满，请稍后再传", 429)
    doc_id = str(uuid.uuid4())
    storage.save_stream(temp_path, content_hash, suffix)
    row = await db.insert_document(
        doc_id=doc_id,
        name=name,
        mime=content_type or "",
        size_bytes=size_bytes,
        storage_key=content_hash + suffix,
        content_hash=content_hash,
        embedding_model=settings.embedding_model,
        embedding_dim=settings.embedding_dim,
    )
    await redis.enqueue_job("ingest_document", doc_id)
    return to_view(row)


# ---------------------------------------------------------------- 入库任务


@observability.observed("ingest.document", capture_input=False)
async def ingest_document(ctx: dict, doc_id: str) -> None:
    """arq 任务入口；任何异常都转成 failed 状态，避免任务无提示丢失。"""
    row = await db.load_for_ingest(doc_id)
    if row is None:
        log.warning("文档 %s 不存在，任务跳过", doc_id)
        return
    try:
        parsed = await _parse(doc_id, row)
        chunks = await asyncio.to_thread(build_chunks, parsed.blocks, row.name)
        if not chunks:
            raise ParseError("没有解析出可索引的内容")
        vectors = await _embed(doc_id, chunks)
        indexed = await db.replace_chunks(
            doc_id,
            row.version,
            chunks,
            vectors,
            parsed.page_count,
            parsed.ocr_pages,
            blocks_to_markdown(parsed.blocks),
        )
        if indexed is not None:
            # PG 已提交；索引写失败抛出去，让 worker 整次重试，不留“已提交但没索引”的静默状态
            await es_index.index_document(doc_id, row.version, indexed)
    except ParseError as exc:
        log.warning("文档 %s 解析失败：%s", doc_id, exc)
        observability.mark_error(str(exc))
        await db.set_status(doc_id, "failed", 0, str(exc))
    except providers.ProviderError as exc:
        log.warning("文档 %s 向量化失败：%s", doc_id, exc)
        observability.mark_error(f"向量化失败：{exc}")
        await db.set_status(doc_id, "failed", 0, f"向量化失败：{exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("文档 %s 入库异常", doc_id)
        observability.mark_error(f"入库失败：{exc}")
        await db.set_status(doc_id, "failed", 0, f"入库失败：{exc}")


@observability.observed("ingest.parse", capture_input=False)
async def _parse(doc_id: str, row: Row) -> ParsedDoc:
    """解析走线程池：docling / openpyxl 都是 CPU 密集，不能占事件循环。"""
    await db.set_status(doc_id, "parsing", 10)
    parsed = await asyncio.to_thread(
        parse_document, storage.path_for(row.storage_key), row.mime or "", row.name
    )
    if (parsed.page_count or 0) > settings.max_pdf_pages:
        raise ParseError(f"超过 {settings.max_pdf_pages} 页")
    await db.set_status(doc_id, "chunking", 40)
    return parsed


async def _embed(doc_id: str, chunks: list[Chunk]) -> list[list[float]]:
    """按供应商批大小分批，批内并发受 EMBED_CONCURRENCY 限制。"""
    await db.set_status(doc_id, "embedding", 55)
    semaphore = asyncio.Semaphore(EMBED_CONCURRENCY)
    vectors: list[list[float] | None] = [None] * len(chunks)

    async def run(start: int) -> None:
        batch = chunks[start : start + providers.EMBED_BATCH]
        async with semaphore:
            result = await providers.embed([item.text for item in batch], "document")
        for offset, vector in enumerate(result):
            vectors[start + offset] = vector

    await asyncio.gather(*(run(i) for i in range(0, len(chunks), providers.EMBED_BATCH)))
    return [vector or [] for vector in vectors]

"""文档领域：上传登记、查询、删除与重试；异步入库见 ingest。"""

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
from sqlalchemy.exc import IntegrityError

from kb.common.config import settings
from kb.common.errors import NotFound, Rejected
from kb.common.utils.parsing import SUPPORTED_SUFFIX, count_pages
from kb.common.utils.storage import storage
from kb.documents import db
from kb.documents.worker.queue import enqueue_ingest, ensure_ingest, is_ingest_active
from kb.retrieval import es_index

log = logging.getLogger(__name__)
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


@dataclass
class OriginalFile:
    """原文件在磁盘上的位置；交给接口层做浏览器预览。"""

    path: Path
    name: str
    mime: str | None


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
    """失败重试：版本号 +1 后重新入队；已在排队/执行时不再重复投递。"""
    row = await db.find_document(doc_id)
    if row is None:
        raise NotFound("文档不存在")
    if await is_ingest_active(redis, doc_id, row.version):
        log.info("文档 %s 版本 %d 仍在排队或执行，跳过重复重跑", doc_id, row.version)
        return to_view(row)
    bumped = await db.bump_version(doc_id, row.version)
    if bumped is None:
        # 并发重跑已经加过版本；返回最新状态，避免同一版本投递两次
        latest = await db.find_document(doc_id)
        if latest is None:
            raise NotFound("文档不存在")
        return to_view(latest)
    try:
        queued = await enqueue_ingest(redis, doc_id, bumped.version)
    except Exception as exc:
        # 版本已加、任务没入队：把原因写进 PG，别让它停在 pending 等对账
        await db.set_status(doc_id, bumped.version, "failed", 0, f"任务入队失败：{exc}")
        raise
    if not queued:
        log.warning("文档 %s 版本 %d 的任务已存在，跳过重复入队", doc_id, bumped.version)
    return to_view(bumped)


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


async def original_file(doc_id: str) -> OriginalFile:
    """读取原文件路径；记录或磁盘文件缺失都按 404 处理。"""
    row = await db.load_original(doc_id)
    if row is None:
        raise NotFound("文档不存在")
    path = storage.path_of(str(row.storage_key))
    if not path.is_file():
        raise NotFound("原始文件已丢失，请重新上传")
    return OriginalFile(path=path, name=str(row.name), mime=row.mime or None)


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
        # 页数与 100MB 级哈希都是阻塞调用，放线程里，别卡住事件循环；
        # 零参 lambda + 显式标注：to_thread 的 ParamSpec 与返回值，部分检查器推不出来
        pages: int | None = await asyncio.to_thread(lambda: count_pages(temp_path, suffix))
        _check_pages(pages, suffix)
        content_hash: str = await asyncio.to_thread(lambda: storage.digest(temp_path))
        existing = await db.find_by_hash(content_hash)
        if existing is not None:
            # 上次可能停在 pending/failed（登记后入队失败、任务被丢弃）：补投一次
            return to_view(await ensure_ingest(redis, existing)), True
        try:
            view = await _register(
                redis, temp_path, name, content_type, content_hash, suffix, size_bytes
            )
        except IntegrityError:
            # 并发上传同一文件：唯一约束兜底，回查后按重复处理，不把 500 抛给用户
            existing = await db.find_by_hash(content_hash)
            if existing is None:
                raise
            return to_view(await ensure_ingest(redis, existing)), True
        return view, False
    finally:
        temp_path.unlink(missing_ok=True)


def check_suffix(name: str) -> str:
    """校验扩展名；.xls 单独提示转存。"""
    suffix = Path(name).suffix.lower()
    if suffix == ".xls":
        raise Rejected("请另存为 .xlsx 后上传", 415)
    if suffix not in SUPPORTED_SUFFIX:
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
    try:
        queued = await enqueue_ingest(redis, doc_id, row.version)
    except Exception as exc:
        # 行已提交、任务没入队：把原因写进 PG，避免用户看到永远 pending 的文档
        await db.set_status(doc_id, row.version, "failed", 0, f"任务入队失败：{exc}")
        raise
    if not queued:
        log.warning("文档 %s 版本 %d 的任务已存在，跳过重复入队", doc_id, row.version)
    return to_view(row)

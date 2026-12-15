"""入库 worker：解析 → 切片 → 向量化 → 写库 → 写索引；以及对账。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from arq import Retry
from arq.connections import ArqRedis
from sqlalchemy.engine import Row

from kb import providers
from kb.common import observability
from kb.common.config import settings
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
from kb.documents.worker.queue import is_ingest_active
from kb.retrieval import es_index

log = logging.getLogger(__name__)
EMBED_CONCURRENCY = 8


class _StageTimeout(RuntimeError):
    """整条流水线超过软超时；消息里带停在哪个阶段。"""


@observability.observed("ingest.document", capture_input=False)
async def ingest_document(ctx: dict, doc_id: str) -> None:
    """arq 任务入口：阶段超时报原因，可重试错误交给 arq 重跑。"""
    row = await db.load_for_ingest(doc_id)
    if row is None:
        log.warning("文档 %s 不存在，任务跳过", doc_id)
        return
    try:
        await _run(doc_id, row)
    except _StageTimeout as exc:
        await _mark_failed(doc_id, row.version, str(exc))
    except ParseError as exc:
        await _mark_failed(doc_id, row.version, str(exc))
    except providers.ProviderError as exc:
        await _handle_provider_error(ctx, doc_id, row.version, exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("文档 %s 入库异常", doc_id)
        await _mark_failed(doc_id, row.version, f"入库失败：{exc}")


async def _run(doc_id: str, row: Row) -> None:
    """跑完整条流水线；写库提交后才碰派生索引。"""
    phase = "解析"
    try:
        # 软超时比 arq 的硬超时早 2 分钟：先自己写失败原因，别让硬超时把状态留在中间态
        async with asyncio.timeout(settings.ingest_soft_timeout_s):
            parsed = await _parse(doc_id, row)
            phase = "切片"
            chunks: list[Chunk] = await asyncio.to_thread(build_chunks, parsed.blocks, row.name)
            if not chunks:
                raise ParseError("没有解析出可索引的内容")
            phase = "向量化"
            vectors = await _embed(doc_id, row, chunks)
            phase = "写库"
            indexed = await db.replace_chunks(
                doc_id,
                row.version,
                chunks,
                vectors,
                parsed.page_count,
                parsed.ocr_pages,
                blocks_to_markdown(parsed.blocks),
            )
    except TimeoutError as exc:
        raise _StageTimeout(
            f"入库超过 {settings.ingest_soft_timeout_s}s，停在「{phase}」阶段"
        ) from exc
    if indexed is None:
        log.info("文档 %s 版本 %d 已被更新的任务取代，丢弃本次结果", doc_id, row.version)
        return
    await _publish_index(doc_id, row.version, indexed)


async def _mark_failed(doc_id: str, version: int, message: str) -> None:
    """失败统一出口：日志、观测与状态一次写完。"""
    log.warning("文档 %s 入库失败：%s", doc_id, message)
    observability.mark_error(message)
    await db.set_status(doc_id, version, "failed", 0, message)


async def _handle_provider_error(
    ctx: dict, doc_id: str, version: int, exc: providers.ProviderError
) -> None:
    """可重试错误交回 arq；重试用尽或不可重试才落 failed。"""
    job_try = int(ctx.get("job_try", 1))
    # 没有 job_id 说明是 evals/seed 这类直接调用，没有队列接住 Retry，按失败处理
    if exc.retryable and "job_id" in ctx and job_try < settings.ingest_max_tries:
        # 状态回到 pending，避免界面上一直停在「向量化」却什么都不发生
        await db.set_status(doc_id, version, "pending", 0, f"第 {job_try} 次失败，稍后重试：{exc}")
        log.warning("文档 %s 第 %d 次失败，%ds 后重试：%s", doc_id, job_try, 15 * job_try, exc)
        raise Retry(defer=min(120, 15 * job_try)) from exc
    await _mark_failed(doc_id, version, f"向量化失败：{exc}")


@observability.observed("ingest.parse", capture_input=False)
async def _parse(doc_id: str, row: Row) -> ParsedDoc:
    """解析走线程池；预算随页数放大，超时是「卡住」而不是「任务本来就重」。"""
    path = storage.path_of(row.storage_key)
    suffix = Path(row.storage_key).suffix.lower()
    pages = await asyncio.to_thread(count_pages, path, suffix)
    budget = settings.ingest_parse_timeout_base_s + (pages or 0) * (
        settings.ingest_parse_timeout_per_page_s
    )
    budget = min(budget, settings.ingest_parse_timeout_max_s)
    await db.set_status(doc_id, row.version, "parsing", 10)
    try:
        async with asyncio.timeout(budget):
            parsed: ParsedDoc = await asyncio.to_thread(
                parse_document, path, row.mime or "", row.name
            )
    except TimeoutError as exc:
        # 线程不能被强行终止，这里只是不再等它；进程退出前它会自己跑完
        label = f"{pages} 页" if pages is not None else "页数未知"
        raise ParseError(f"解析超过 {budget:.0f}s（{label}）") from exc
    if (parsed.page_count or 0) > settings.max_pdf_pages:
        raise ParseError(f"超过 {settings.max_pdf_pages} 页")
    await db.set_status(doc_id, row.version, "chunking", 40)
    return parsed


async def _embed(doc_id: str, row: Row, chunks: list[Chunk]) -> list[list[float]]:
    """按供应商批大小分批，批内并发受 EMBED_CONCURRENCY 限制。"""
    await db.set_status(doc_id, row.version, "embedding", 55)
    semaphore = asyncio.Semaphore(EMBED_CONCURRENCY)
    vectors: list[list[float] | None] = [None] * len(chunks)

    async def run(start: int) -> None:
        batch = chunks[start : start + providers.EMBED_BATCH]
        async with semaphore:
            result = await providers.embed([item.text for item in batch], "document")
        for offset, vector in enumerate(result):
            vectors[start + offset] = vector

    tasks = [asyncio.create_task(run(i)) for i in range(0, len(chunks), providers.EMBED_BATCH)]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        # 一批失败就取消其余批次，别让超时/失败后继续烧 embedding 配额
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return [vector or [] for vector in vectors]


async def _index_keywords(doc_id: str, version: int, rows: list[tuple[int, str]]) -> None:
    """ES 是派生数据：重试 3 次仍失败就留在 PG，等启动对账重建，不重跑整篇。"""
    for attempt in range(3):
        try:
            await es_index.index_document(doc_id, version, rows)
            return
        except Exception as exc:  # noqa: BLE001 - 索引失败不能把已就绪的文档翻成 failed
            if attempt == 2:
                log.warning("关键词索引写入失败 doc_id=%s，等对账重建：%s", doc_id, exc)
                observability.mark_error(f"关键词索引写入失败：{exc}")
                return
            await asyncio.sleep(1.0 * (attempt + 1))


async def _publish_index(doc_id: str, version: int, rows: list[tuple[int, str]]) -> None:
    """写索引有独立预算：PG 已提交，超时/失败都留给对账，不把整篇任务拖重跑。"""
    try:
        async with asyncio.timeout(settings.ingest_index_timeout_s):
            await _index_keywords(doc_id, version, rows)
    except TimeoutError:
        log.warning("文档 %s 关键词索引超时，等对账重建", doc_id)
        observability.mark_error("关键词索引超时")


async def reap_stale_documents(ctx: dict) -> None:
    """对账：停在中间态、任务却已不在队列/执行的文档标 failed。

    崩溃恢复靠 arq 的 in-progress 过期重投；这里补的是「任务已被 arq 丢弃
    （重试耗尽、队列被清空）但状态还停在中间态」的窗口。
    """
    redis: ArqRedis = ctx["redis"]
    stale = await db.list_stale_documents(settings.ingest_stale_after_s)
    for row in stale:
        if await is_ingest_active(redis, str(row.id), row.version):
            continue
        log.warning("文档 %s（%s）停在 %s 且任务不在队列，标记失败", row.id, row.name, row.status)
        await db.set_status(str(row.id), row.version, "failed", 0, "任务中断且不在队列，请重试")

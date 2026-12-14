"""入库任务的队列约定：任务 id、投递、状态判断与补投。"""

from __future__ import annotations

import logging

from arq.connections import ArqRedis
from arq.jobs import Job, JobStatus
from sqlalchemy.engine import Row

from kb.documents import db

log = logging.getLogger(__name__)

INGEST_TASK = "ingest_document"
ACTIVE_JOB_STATES = frozenset({JobStatus.deferred, JobStatus.queued, JobStatus.in_progress})


def ingest_job_id(doc_id: str, version: int) -> str:
    """任务 id 带版本号：同版本重复投递被 arq 合并，重跑先 bump 版本换新 id。"""
    return f"ingest:{doc_id}:{version}"


async def enqueue_ingest(redis: ArqRedis, doc_id: str, version: int) -> bool:
    """投递解析任务；同版本已有排队/执行/保留结果时返回 False。"""
    job = await redis.enqueue_job(INGEST_TASK, doc_id, _job_id=ingest_job_id(doc_id, version))
    return job is not None


async def is_ingest_active(redis: ArqRedis, doc_id: str, version: int) -> bool:
    """该版本的任务是否还在队列里或正在执行。"""
    status = await Job(ingest_job_id(doc_id, version), redis).status()
    return status in ACTIVE_JOB_STATES


async def ensure_ingest(redis: ArqRedis, row: Row) -> Row:
    """确保未就绪文档有活跃任务；返回最新行，供重复上传时补投。"""
    if row.status == "ready":
        return row
    if await is_ingest_active(redis, str(row.id), row.version):
        return row
    bumped = await db.bump_version(str(row.id), row.version)
    if bumped is None:
        # 并发请求已经 bump 并入队，读最新状态即可
        return await db.find_document(str(row.id)) or row
    if not await enqueue_ingest(redis, str(row.id), bumped.version):
        log.warning("文档 %s 版本 %d 的任务已存在，跳过重复入队", row.id, bumped.version)
    return bumped

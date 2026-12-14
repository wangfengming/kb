"""入库任务：重试、超时、失败落库与对账。"""

import asyncio
import time

import pytest
from arq import Retry
from docs_fakes import DocRow, returns, status_recorder

from kb import providers
from kb.common.config import settings
from kb.common.utils.parsing import ParseError
from kb.documents import db
from kb.documents.worker import ingest


def _provider_error(retryable: bool):
    async def call(doc_id, row):
        raise providers.ProviderError("限流", retryable=retryable)

    return call


def test_ingest_retries_retryable_provider_error(monkeypatch):
    row = DocRow(status="parsing", version=2)
    seen, record = status_recorder()
    monkeypatch.setattr(db, "load_for_ingest", returns(row))
    monkeypatch.setattr(db, "set_status", record)
    monkeypatch.setattr(ingest, "_parse", _provider_error(retryable=True))

    with pytest.raises(Retry):
        asyncio.run(ingest.ingest_document({"job_id": "ingest:doc:2", "job_try": 1}, row.id))

    assert seen == [(2, "pending", "第 1 次失败，稍后重试：限流")]


def test_ingest_without_job_context_fails_instead_of_retrying(monkeypatch):
    """evals/seed 直接调用时没有队列接住 Retry，应按失败落库。"""
    row = DocRow(status="embedding", version=2)
    seen, record = status_recorder()
    monkeypatch.setattr(db, "load_for_ingest", returns(row))
    monkeypatch.setattr(db, "set_status", record)
    monkeypatch.setattr(ingest, "_parse", _provider_error(retryable=True))

    asyncio.run(ingest.ingest_document({}, row.id))

    assert seen == [(2, "failed", "向量化失败：限流")]


def test_ingest_marks_failed_when_retries_exhausted(monkeypatch):
    row = DocRow(status="embedding", version=2)
    seen, record = status_recorder()
    monkeypatch.setattr(db, "load_for_ingest", returns(row))
    monkeypatch.setattr(db, "set_status", record)
    monkeypatch.setattr(ingest, "_parse", _provider_error(retryable=True))

    asyncio.run(
        ingest.ingest_document(
            {"job_id": "ingest:doc:2", "job_try": settings.ingest_max_tries}, row.id
        )
    )

    assert seen == [(2, "failed", "向量化失败：限流")]


def test_ingest_fails_fast_on_non_retryable_provider_error(monkeypatch):
    row = DocRow(status="embedding", version=2)
    seen, record = status_recorder()
    monkeypatch.setattr(db, "load_for_ingest", returns(row))
    monkeypatch.setattr(db, "set_status", record)
    monkeypatch.setattr(ingest, "_parse", _provider_error(retryable=False))

    asyncio.run(ingest.ingest_document({"job_try": 1}, row.id))

    assert seen == [(2, "failed", "向量化失败：限流")]


def test_ingest_marks_failed_on_parse_error(monkeypatch):
    row = DocRow(status="parsing", version=2)
    seen, record = status_recorder()
    monkeypatch.setattr(db, "load_for_ingest", returns(row))
    monkeypatch.setattr(db, "set_status", record)

    async def broken(doc_id, row):
        raise ParseError("没有解析出可索引的内容")

    monkeypatch.setattr(ingest, "_parse", broken)

    asyncio.run(ingest.ingest_document({"job_try": 1}, row.id))

    assert seen == [(2, "failed", "没有解析出可索引的内容")]


def test_ingest_soft_timeout_records_stage(monkeypatch):
    row = DocRow(status="parsing", version=2)
    seen, record = status_recorder()
    monkeypatch.setattr(db, "load_for_ingest", returns(row))
    monkeypatch.setattr(db, "set_status", record)
    monkeypatch.setattr(settings, "ingest_soft_timeout_s", 0.01)

    async def slow(doc_id, row):
        await asyncio.sleep(0.2)

    monkeypatch.setattr(ingest, "_parse", slow)

    asyncio.run(ingest.ingest_document({"job_try": 1}, row.id))

    assert seen[0][0] == 2
    assert seen[0][1] == "failed"
    assert "停在「解析」阶段" in (seen[0][2] or "")


def test_parse_timeout_scales_with_pages(monkeypatch):
    row = DocRow(status="parsing", version=2)
    monkeypatch.setattr(ingest, "count_pages", lambda path, suffix: 10)
    monkeypatch.setattr(ingest, "parse_document", lambda *args: time.sleep(0.3))
    monkeypatch.setattr(settings, "ingest_parse_timeout_base_s", 0.05)
    monkeypatch.setattr(settings, "ingest_parse_timeout_per_page_s", 0.0)
    _, record = status_recorder()
    monkeypatch.setattr(db, "set_status", record)

    with pytest.raises(ParseError, match="解析超过"):
        asyncio.run(ingest._parse(row.id, row))


def test_reap_marks_only_orphans_failed(monkeypatch):
    active = DocRow(doc_id="22222222-2222-2222-2222-222222222222", status="parsing", version=1)
    orphan = DocRow(doc_id="33333333-3333-3333-3333-333333333333", status="embedding", version=2)
    monkeypatch.setattr(db, "list_stale_documents", returns([active, orphan]))

    async def fake_active(redis, doc_id, version):
        return doc_id == active.id

    monkeypatch.setattr(ingest, "is_ingest_active", fake_active)
    marked: list[tuple[str, str]] = []

    async def fake_set(doc_id, version, status, progress, error=None):
        marked.append((doc_id, status))

    monkeypatch.setattr(db, "set_status", fake_set)

    asyncio.run(ingest.reap_stale_documents({"redis": object()}))

    assert marked == [(orphan.id, "failed")]

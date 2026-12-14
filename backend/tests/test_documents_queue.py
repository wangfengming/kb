"""任务 id、投递去重与重复上传补投。"""

import asyncio

from docs_fakes import DocRow, boom, returns

from kb.documents import db
from kb.documents.worker import queue


class _FakeRedis:
    def __init__(self, job=None) -> None:
        self.job = job
        self.calls: list[tuple[str, tuple, dict]] = []

    async def enqueue_job(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        return self.job


def test_enqueue_ingest_scopes_job_id_by_version():
    redis = _FakeRedis(job=object())

    assert asyncio.run(queue.enqueue_ingest(redis, "doc-1", 4)) is True

    name, args, kwargs = redis.calls[0]
    assert name == "ingest_document"
    assert args == ("doc-1",)
    assert kwargs["_job_id"] == "ingest:doc-1:4"


def test_enqueue_ingest_reports_duplicate():
    assert asyncio.run(queue.enqueue_ingest(_FakeRedis(job=None), "doc-1", 4)) is False


def test_ensure_ingest_resumes_failed_document(monkeypatch):
    row = DocRow(status="failed", version=2)
    bumped = DocRow(status="pending", version=3)
    monkeypatch.setattr(queue, "is_ingest_active", returns(False))
    monkeypatch.setattr(db, "bump_version", returns(bumped))
    queued: list[tuple[str, int]] = []

    async def fake_enqueue(redis, doc_id, version):
        queued.append((doc_id, version))
        return True

    monkeypatch.setattr(queue, "enqueue_ingest", fake_enqueue)

    result = asyncio.run(queue.ensure_ingest(object(), row))

    assert result is bumped
    assert queued == [(row.id, 3)]


def test_ensure_ingest_leaves_ready_document_alone(monkeypatch):
    row = DocRow(status="ready", version=2)
    monkeypatch.setattr(db, "bump_version", boom)

    assert asyncio.run(queue.ensure_ingest(object(), row)) is row

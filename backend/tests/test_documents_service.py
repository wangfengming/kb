"""文档用例：查询、重试与上传去重。"""

import asyncio

import pytest
from docs_fakes import DocRow, boom, returns, status_recorder
from sqlalchemy.exc import IntegrityError

from kb.common.errors import NotFound
from kb.documents import db, service


class _Row:
    """模拟 SQLAlchemy Row：只能通过 _mapping 取列名到值的映射。"""

    def __init__(self) -> None:
        self._mapping = {
            "ord": 1,
            "page": 2,
            "heading_path": "制度 > 住宿",
            "text": "正文",
            "ocr": False,
        }


class _FakeStorage:
    """上传路径只用到摘要与落盘，不碰真实 var/files。"""

    def digest(self, path) -> str:
        return "hash"

    def save_stream(self, src, content_hash: str, suffix: str = "") -> None:
        """不落盘：用例只验证登记与入队分支。"""


class _FakeRedis:
    async def zcard(self, name: str) -> int:
        return 0


class _OriginalRow:
    """原文件查询只用到 storage_key / name / mime。"""

    def __init__(self) -> None:
        self.storage_key = "abc.pdf"
        self.name = "制度.pdf"
        self.mime = "application/pdf"


async def _stream():
    yield b"data"


def test_list_chunks_serializes_row_mapping_and_clamps_limit(monkeypatch):
    seen: dict[str, int] = {}

    async def fake_list_chunks(doc_id: str, limit: int, offset: int) -> list[_Row]:
        seen["limit"] = limit
        return [_Row()]

    monkeypatch.setattr(db, "list_chunks", fake_list_chunks)

    rows = asyncio.run(service.list_chunks("doc-1", 500, 0))

    assert seen["limit"] == 100
    assert rows == [_Row()._mapping]


def test_reprocess_keeps_document_when_job_still_active(monkeypatch):
    row = DocRow(status="embedding", version=3)
    monkeypatch.setattr(db, "find_document", returns(row))
    monkeypatch.setattr(service, "is_ingest_active", returns(True))
    monkeypatch.setattr(db, "bump_version", boom)

    view = asyncio.run(service.reprocess_document(object(), row.id))

    assert view.status == "embedding"
    assert view.id == row.id


def test_reprocess_bumps_version_and_enqueues(monkeypatch):
    row = DocRow(status="failed", version=3)
    bumped = DocRow(status="pending", version=4)
    monkeypatch.setattr(db, "find_document", returns(row))
    monkeypatch.setattr(service, "is_ingest_active", returns(False))
    monkeypatch.setattr(db, "bump_version", returns(bumped))
    queued: list[tuple[str, int]] = []

    async def fake_enqueue(redis, doc_id, version):
        queued.append((doc_id, version))
        return True

    monkeypatch.setattr(service, "enqueue_ingest", fake_enqueue)

    view = asyncio.run(service.reprocess_document(object(), row.id))

    assert view.status == "pending"
    assert queued == [(row.id, 4)]


def test_reprocess_returns_latest_when_concurrent_bump_wins(monkeypatch):
    row = DocRow(status="failed", version=3)
    latest = DocRow(status="pending", version=4)
    monkeypatch.setattr(db, "find_document", returns(latest))
    monkeypatch.setattr(service, "is_ingest_active", returns(False))
    monkeypatch.setattr(db, "bump_version", returns(None))
    monkeypatch.setattr(service, "enqueue_ingest", boom)

    view = asyncio.run(service.reprocess_document(object(), row.id))

    assert view.status == "pending"
    assert view.id == latest.id


def test_reprocess_marks_failed_when_enqueue_breaks(monkeypatch):
    row = DocRow(status="failed", version=3)
    bumped = DocRow(status="pending", version=4)
    monkeypatch.setattr(db, "find_document", returns(row))
    monkeypatch.setattr(service, "is_ingest_active", returns(False))
    monkeypatch.setattr(db, "bump_version", returns(bumped))
    seen, record = status_recorder()
    monkeypatch.setattr(db, "set_status", record)

    async def broken(redis, doc_id, version):
        raise RuntimeError("redis down")

    monkeypatch.setattr(service, "enqueue_ingest", broken)

    with pytest.raises(RuntimeError, match="redis down"):
        asyncio.run(service.reprocess_document(object(), row.id))

    assert seen == [(4, "failed", "任务入队失败：redis down")]


def test_upload_race_hits_unique_constraint_and_returns_duplicate(monkeypatch):
    existing = DocRow(status="pending", version=1)
    monkeypatch.setattr(service, "storage", _FakeStorage())
    monkeypatch.setattr(service, "count_pages", lambda *args: None)
    found = iter([None, existing])

    async def fake_find(content_hash: str):
        return next(found)

    async def conflict(**kwargs):
        raise IntegrityError("insert", {}, Exception("dup"))

    monkeypatch.setattr(db, "find_by_hash", fake_find)
    monkeypatch.setattr(db, "insert_document", conflict)
    monkeypatch.setattr(service, "ensure_ingest", returns(existing))

    view, duplicate = asyncio.run(
        service.create_from_upload(_FakeRedis(), _stream(), "a.pdf", "application/pdf", 4)
    )

    assert duplicate is True
    assert view.id == existing.id


def test_duplicate_upload_returns_ensured_view(monkeypatch):
    existing = DocRow(status="failed", version=2)
    bumped = DocRow(status="pending", version=3)
    monkeypatch.setattr(service, "storage", _FakeStorage())
    monkeypatch.setattr(service, "count_pages", lambda *args: None)
    monkeypatch.setattr(db, "find_by_hash", returns(existing))
    monkeypatch.setattr(service, "ensure_ingest", returns(bumped))

    view, duplicate = asyncio.run(
        service.create_from_upload(_FakeRedis(), _stream(), "a.pdf", "application/pdf", 4)
    )

    assert duplicate is True
    assert view.status == "pending"


def test_original_file_returns_saved_file(monkeypatch, tmp_path):
    path = tmp_path / "abc.pdf"
    path.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(db, "load_original", returns(_OriginalRow()))
    monkeypatch.setattr(service.storage, "path_of", lambda key: path)

    original = asyncio.run(service.original_file("doc-1"))

    assert original.path == path
    assert original.name == "制度.pdf"
    assert original.mime == "application/pdf"


def test_original_file_missing_on_disk_is_not_found(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "load_original", returns(_OriginalRow()))
    monkeypatch.setattr(service.storage, "path_of", lambda key: tmp_path / "gone.pdf")

    with pytest.raises(NotFound):
        asyncio.run(service.original_file("doc-1"))


def test_original_file_unknown_document_is_not_found(monkeypatch):
    monkeypatch.setattr(db, "load_original", returns(None))

    with pytest.raises(NotFound):
        asyncio.run(service.original_file("doc-1"))

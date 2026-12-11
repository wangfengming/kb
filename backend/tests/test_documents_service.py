import asyncio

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


def test_list_chunks_serializes_row_mapping_and_clamps_limit(monkeypatch):
    seen: dict[str, int] = {}

    async def fake_list_chunks(doc_id: str, limit: int, offset: int) -> list[_Row]:
        seen["limit"] = limit
        return [_Row()]

    monkeypatch.setattr(db, "list_chunks", fake_list_chunks)

    rows = asyncio.run(service.list_chunks("doc-1", 500, 0))

    assert seen["limit"] == 100
    assert rows == [_Row()._mapping]

"""键集翻页的公共契约：整批交出、水位取本批最后一条、空页终止。

会话索引与切片索引的重建都按这一形状翻页；水位取错（取第一条、没推进）会漏数据，
水位不推进就会原地打转，两者在重建期都不会报错，只留下对不上的索引。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

from kb.chat.db import conversation_index
from kb.retrieval import es_index


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return self._rows


class _FakeConn:
    """按水位返回下一页：只有水位报出上一页最后一条 id 时才能拿到数据。"""

    def __init__(self, pages: dict[Any, list[Any]]) -> None:
        self._pages = pages
        self.seen: list[Any] = []

    async def execute(self, stmt: Any) -> _FakeResult:
        after = _water_mark(stmt)
        self.seen.append(after)
        return _FakeResult(self._pages.get(after, []))


def _water_mark(stmt: Any) -> Any:
    """取键集比较的绑定值；其余条件（状态、role、limit）是常量，键名带 id 的才是水位。"""
    return next(value for key, value in stmt.compile().params.items() if key.startswith("id"))


async def _collect(batches: AsyncIterator[list[Any]]) -> list[list[Any]]:
    return [batch async for batch in batches]


def test_titles_paging_advances_by_last_id():
    conn = _FakeConn(
        {
            conversation_index._NIL_UUID: [
                SimpleNamespace(id="0ff3", title="旧标题", first_message="第一问"),
                SimpleNamespace(id="2", title=None, first_message=None),
            ],
            "2": [SimpleNamespace(id="3", title="新标题", first_message="第三问")],
            "3": [],
        }
    )

    batches = asyncio.run(_collect(conversation_index._iter_titles(conn)))

    assert batches == [
        [
            ("0ff3", {"title": "旧标题", "first_message": "第一问"}),
            ("2", {"title": "", "first_message": ""}),
        ],
        [("3", {"title": "新标题", "first_message": "第三问"})],
    ]
    assert conn.seen == [conversation_index._NIL_UUID, "2", "3"]


def test_ready_rows_paging_advances_by_last_id():
    conn = _FakeConn(
        {
            0: [
                SimpleNamespace(id=1, doc_id="d1", text="甲", version=2),
                SimpleNamespace(id=2, doc_id="d1", text="乙", version=2),
            ],
            2: [SimpleNamespace(id=3, doc_id="d2", text="丙", version=1)],
            3: [],
        }
    )

    batches = asyncio.run(_collect(es_index._iter_ready_rows(conn)))

    assert batches == [[(1, "d1", "甲", 2), (2, "d1", "乙", 2)], [(3, "d2", "丙", 1)]]
    assert conn.seen == [0, 2, 3]

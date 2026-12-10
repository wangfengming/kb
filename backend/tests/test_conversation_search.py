"""会话标题检索：ES 顺序、ES 不可用降级，以及建会话/改名的索引写入。"""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx

from kb.chat import conversation_index, conversations, conversations_db
from kb.common import es
from kb.common.config import settings


def _row(conv_id: str, title: str) -> SimpleNamespace:
    """db 层返回 SQLAlchemy Row（属性访问），mock 对齐同一语义。"""
    return SimpleNamespace(
        id=conv_id,
        title=title,
        message_count=2,
        last_active_at=datetime(2026, 12, 10, tzinfo=UTC),
    )


def _run_with_es(monkeypatch, handler, action):
    """把 ES 的客户端换成 MockTransport，跑完关掉。"""

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://es")
        monkeypatch.setattr(es, "_client", client)
        try:
            return await action()
        finally:
            await client.aclose()

    return asyncio.run(run())


def test_list_conversations_keeps_es_relevance_order(monkeypatch):
    async def fake_search(keyword: str, limit: int) -> list[str]:
        assert (keyword, limit) == ("知识", 20)
        return ["b", "a"]

    async def fake_by_ids(ids: list[str]):
        # 回表顺序与 ES 不同，最终要对齐 ES
        return [_row("a", "甲"), _row("b", "乙")]

    monkeypatch.setattr(conversation_index, "search_titles", fake_search)
    monkeypatch.setattr(conversations_db, "list_by_ids", fake_by_ids)

    rows = asyncio.run(conversations.list_conversations(20, "  知识 "))

    assert [row["id"] for row in rows] == ["b", "a"]
    assert "snippet" not in rows[0]


def test_list_conversations_falls_back_to_title_like_when_es_down(monkeypatch):
    async def down(keyword: str, limit: int) -> list[str]:
        raise httpx.ConnectError("connection refused")

    calls: dict[str, tuple[str, int]] = {}

    async def fake_like(keyword: str, limit: int):
        calls["args"] = (keyword, limit)
        return [_row("a", "知识库")]

    monkeypatch.setattr(conversation_index, "search_titles", down)
    monkeypatch.setattr(conversations_db, "list_by_title_like", fake_like)

    rows = asyncio.run(conversations.list_conversations(20, "知识"))

    assert calls["args"] == ("知识", 20)
    assert [row["id"] for row in rows] == ["a"]


def test_list_conversations_without_keyword_uses_recent(monkeypatch):
    async def fake_recent(limit: int):
        assert limit == 10
        return [_row("a", "甲")]

    async def should_not_search(*args: object, **kwargs: object) -> list[str]:
        raise AssertionError("无关键词不该查 ES")

    monkeypatch.setattr(conversations_db, "list_recent", fake_recent)
    monkeypatch.setattr(conversation_index, "search_titles", should_not_search)

    rows = asyncio.run(conversations.list_conversations(10, "   "))

    assert [row["id"] for row in rows] == ["a"]


def test_new_conversation_indexes_title_in_background(monkeypatch):
    written: list[tuple[str, str, bool]] = []

    async def fake_ensure(conv_id: str | None, title: str) -> tuple[str, str | None]:
        return "c1", "首条消息"

    async def fake_index(conv_id: str, title: str, *, create_only: bool = False) -> None:
        written.append((conv_id, title, create_only))

    monkeypatch.setattr(conversations_db, "ensure_conversation", fake_ensure)
    monkeypatch.setattr(conversation_index, "index_title", fake_index)

    async def run() -> str:
        conv_id, _title = await conversations.ensure_conversation(None, "首条消息")
        await asyncio.sleep(0.01)
        return conv_id

    assert asyncio.run(run()) == "c1"
    # create_only：改名先落到 ES 时，建会话的旧标题不能覆盖回去
    assert written == [("c1", "首条消息", True)]


def test_rename_writes_new_title_to_es(monkeypatch):
    written: list[tuple[str, str, bool]] = []

    async def fake_rename(conv_id: str, title: str) -> bool:
        return True

    async def fake_index(conv_id: str, title: str, *, create_only: bool = False) -> None:
        written.append((conv_id, title, create_only))

    monkeypatch.setattr(conversations_db, "rename_conversation", fake_rename)
    monkeypatch.setattr(conversation_index, "index_title", fake_index)

    assert asyncio.run(conversations.rename_conversation("c1", "  新标题  "))
    assert written == [("c1", "新标题", False)]


def test_rename_missing_conversation_skips_es(monkeypatch):
    async def missing(conv_id: str, title: str) -> bool:
        return False

    async def should_not_index(*args: object, **kwargs: object) -> None:
        raise AssertionError("会话不存在不该写索引")

    monkeypatch.setattr(conversations_db, "rename_conversation", missing)
    monkeypatch.setattr(conversation_index, "index_title", should_not_index)

    assert not asyncio.run(conversations.rename_conversation("c1", "新标题"))


def test_rename_survives_es_failure(monkeypatch):
    """ES 写失败只影响搜索，改名本身必须成功。"""

    async def fake_rename(conv_id: str, title: str) -> bool:
        return True

    async def down(conv_id: str, title: str, *, create_only: bool = False) -> None:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(conversations_db, "rename_conversation", fake_rename)
    monkeypatch.setattr(conversation_index, "index_title", down)

    assert asyncio.run(conversations.rename_conversation("c1", "新标题"))


def test_list_conversations_drops_ids_missing_in_pg(monkeypatch):
    """ES 里可能残留已删会话，回表拿不到的直接丢弃。"""

    async def fake_search(keyword: str, limit: int) -> list[str]:
        return ["b", "gone"]

    async def fake_by_ids(ids: list[str]):
        return [_row("b", "乙")]

    monkeypatch.setattr(conversation_index, "search_titles", fake_search)
    monkeypatch.setattr(conversations_db, "list_by_ids", fake_by_ids)

    rows = asyncio.run(conversations.list_conversations(20, "乙"))

    assert [row["id"] for row in rows] == ["b"]


def test_delete_removes_title_from_es(monkeypatch):
    removed: list[str] = []

    async def fake_delete(conv_id: str) -> bool:
        return True

    async def fake_remove(conv_id: str) -> None:
        removed.append(conv_id)

    monkeypatch.setattr(conversations_db, "delete_conversation", fake_delete)
    monkeypatch.setattr(conversation_index, "remove_title", fake_remove)

    assert asyncio.run(conversations.delete_conversation("c1"))
    assert removed == ["c1"]


def test_es_conversation_search_returns_hit_order(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"hits": {"hits": [{"_id": "a"}, {"_id": "b"}]}})

    ids = _run_with_es(monkeypatch, handler, lambda: conversation_index.search_titles("知识", 5))

    assert ids == ["a", "b"]
    assert seen["path"] == f"/{settings.es_conversation_index}/_search"
    assert seen["body"]["size"] == 5
    assert seen["body"]["query"]["match"]["title"] == {"query": "知识"}


def test_es_create_only_tolerates_conflict(monkeypatch):
    """建会话用 op_type=create：标题已存在说明改名先写入，旧标题必须放弃。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["op_type"])
        return httpx.Response(409, json={"result": "version_conflict"})

    _run_with_es(
        monkeypatch,
        handler,
        lambda: conversation_index.index_title("a", "标题", create_only=True),
    )

    assert seen == ["create"]

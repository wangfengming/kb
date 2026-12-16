"""会话标题检索：ES 顺序、ES 不可用降级，以及建会话/改名的索引写入。"""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx

from kb.chat.db import conversation_index, message_index
from kb.chat.db import conversations as conversations_db
from kb.chat.service import conversations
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


def test_new_conversation_indexes_first_message_in_background(monkeypatch):
    written: list[tuple[str, str, str | None, bool]] = []

    async def fake_ensure(conv_id: str | None) -> tuple[str, bool]:
        return "c1", True

    async def fake_index(
        conv_id: str, title: str, *, first_message: str | None = None, create_only: bool = False
    ) -> None:
        written.append((conv_id, title, first_message, create_only))

    monkeypatch.setattr(conversations_db, "ensure_conversation", fake_ensure)
    monkeypatch.setattr(conversation_index, "index_title", fake_index)

    async def run() -> str:
        conv_id, _created = await conversations.ensure_conversation(None, "首条消息")
        await asyncio.sleep(0.01)
        return conv_id

    assert asyncio.run(run()) == "c1"
    # 建会话时还没有标题，只写原话；create_only 保证不覆盖先落地的改名
    assert written == [("c1", "", "首条消息", True)]


def test_rename_writes_new_title_to_es(monkeypatch):
    written: list[tuple[str, str, str | None, bool]] = []

    async def fake_rename(conv_id: str, title: str) -> bool:
        return True

    async def fake_index(
        conv_id: str, title: str, *, first_message: str | None = None, create_only: bool = False
    ) -> None:
        written.append((conv_id, title, first_message, create_only))

    monkeypatch.setattr(conversations_db, "rename_conversation", fake_rename)
    monkeypatch.setattr(conversation_index, "index_title", fake_index)

    assert asyncio.run(conversations.rename_conversation("c1", "  新标题  "))
    assert written == [("c1", "新标题", None, False)]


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

    async def down(
        conv_id: str, title: str, *, first_message: str | None = None, create_only: bool = False
    ) -> None:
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
    assert seen["body"]["query"]["multi_match"] == {
        "query": "知识",
        "fields": ["title^3", "first_message"],
    }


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


def test_es_create_writes_first_message(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"result": "created"})

    _run_with_es(
        monkeypatch,
        handler,
        lambda: conversation_index.index_title("a", "标题", first_message="原话", create_only=True),
    )

    assert seen["path"] == f"/{settings.es_conversation_index}/_doc/a"
    assert seen["body"] == {"title": "标题", "first_message": "原话"}


def test_es_rename_updates_title_only(monkeypatch):
    """整文档覆盖会把 first_message 抹掉，改名只能局部更新 title。"""
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"result": "updated"})

    _run_with_es(monkeypatch, handler, lambda: conversation_index.index_title("a", "新标题"))

    assert seen["path"] == f"/{settings.es_conversation_index}/_update/a"
    assert seen["body"] == {"doc": {"title": "新标题"}}


def test_es_rename_missing_doc_is_ignored(monkeypatch):
    """建会话时 ES 不可用：改名找不到文档，等启动对账补，不在改名路径里重建。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"type": "document_missing_exception"}})

    _run_with_es(monkeypatch, handler, lambda: conversation_index.index_title("a", "新标题"))


def test_es_title_missing_doc_is_recreated_with_first_message(monkeypatch):
    """建会话的索引慢于起名：局部更新 404 时用带原文的建文档补上。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/_update/a"):
            return httpx.Response(404, json={"error": {"type": "document_missing_exception"}})
        return httpx.Response(201, json={"result": "created"})

    _run_with_es(
        monkeypatch,
        handler,
        lambda: conversation_index.index_title("a", "新标题", first_message="原话"),
    )

    assert seen == [
        f"POST /{settings.es_conversation_index}/_update/a",
        f"PUT /{settings.es_conversation_index}/_doc/a",
    ]


def _mapping_handler(properties: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"kb": {"mappings": {"properties": properties}}})

    return handler


def test_mapping_stale_detects_missing_field(monkeypatch):
    async def action() -> bool:
        return await conversation_index._mapping_stale(await es.get_client())

    current = conversation_index.INDEX_BODY["mappings"]["properties"]
    stale = _run_with_es(monkeypatch, _mapping_handler({"title": current["title"]}), action)
    assert stale


def test_mapping_is_fresh_when_fields_match(monkeypatch):
    async def action() -> bool:
        return await conversation_index._mapping_stale(await es.get_client())

    properties = conversation_index.INDEX_BODY["mappings"]["properties"]
    stale = _run_with_es(monkeypatch, _mapping_handler(properties), action)
    assert not stale


def test_generated_title_is_stored_before_indexing(monkeypatch):
    written: list[str] = []

    async def fake_generate(message: str) -> tuple[str | None, dict]:
        return "差旅报销标准", {}

    async def stored(conv_id: str, title: str) -> bool:
        return True

    async def fake_index(
        conv_id: str, title: str, *, first_message: str | None = None, create_only: bool = False
    ) -> None:
        written.append(title)

    monkeypatch.setattr(conversations.title_service, "generate_title", fake_generate)
    monkeypatch.setattr(conversations_db, "set_generated_title", stored)
    monkeypatch.setattr(conversation_index, "index_title", fake_index)

    async def run() -> str | None:
        return await conversations.start_title_generation("c1", "住宿标准是多少")

    assert asyncio.run(run()) == "差旅报销标准"
    assert written == ["差旅报销标准"]


def test_generated_title_records_model_usage(monkeypatch):
    """起名是独立模型调用，用量也要进会话累计。"""
    recorded: list[tuple[str, dict]] = []

    async def fake_generate(message: str) -> tuple[str | None, dict]:
        return "差旅报销标准", {"prompt_tokens": 10, "completion_tokens": 2}

    async def fake_record(conv_id: str, usage: dict) -> None:
        recorded.append((conv_id, usage))

    async def stored(conv_id: str, title: str) -> bool:
        return True

    async def fake_index(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(conversations.title_service, "generate_title", fake_generate)
    monkeypatch.setattr(conversations.usage_service, "record", fake_record)
    monkeypatch.setattr(conversations_db, "set_generated_title", stored)
    monkeypatch.setattr(conversation_index, "index_title", fake_index)

    async def run() -> str | None:
        return await conversations.start_title_generation("c1", "住宿标准是多少")

    asyncio.run(run())

    assert recorded == [("c1", {"prompt_tokens": 10, "completion_tokens": 2})]


def test_generated_title_does_not_override_rename(monkeypatch):
    """用户改过名（CAS 没更新到）就不写索引，标题保持用户输入。"""

    async def fake_generate(message: str) -> tuple[str | None, dict]:
        return "起名结果", {}

    async def kept(conv_id: str, title: str) -> bool:
        return False

    async def should_not_index(*args: object, **kwargs: object) -> None:
        raise AssertionError("没落库就不该写索引")

    monkeypatch.setattr(conversations.title_service, "generate_title", fake_generate)
    monkeypatch.setattr(conversations_db, "set_generated_title", kept)
    monkeypatch.setattr(conversation_index, "index_title", should_not_index)

    async def run() -> str | None:
        return await conversations.start_title_generation("c1", "住宿标准是多少")

    assert asyncio.run(run()) is None


def test_content_scope_merges_title_and_message_hits(monkeypatch):
    """内容命中补在标题命中之后，片段说明为什么命中；同一会话只出现一次。"""

    async def fake_titles(keyword: str, limit: int) -> list[str]:
        assert (keyword, limit) == ("pnpm", 10)
        return ["b"]

    async def fake_content(keyword: str, limit: int) -> list[tuple[str, str]]:
        assert (keyword, limit) == ("pnpm", 10)
        # 同一会话命中两条时只留第一条片段
        return [("c", "\u0001统一用 pnpm\u0002，别用 npm"), ("b", "重复命中")]

    async def fake_by_ids(_ids: list[str]):
        return [_row("b", "乙"), _row("c", "丙")]

    monkeypatch.setattr(conversation_index, "search_titles", fake_titles)
    monkeypatch.setattr(message_index, "search_conversations", fake_content)
    monkeypatch.setattr(conversations_db, "list_by_ids", fake_by_ids)

    rows = asyncio.run(conversations.list_conversations(10, "pnpm", "title_and_content"))

    assert [row["id"] for row in rows] == ["b", "c"]
    # 服务层不改写片段：高亮标记要一路传到前端
    assert rows[1]["snippet"] == "\u0001统一用 pnpm\u0002，别用 npm"


def test_content_scope_degrades_to_like_on_both_paths(monkeypatch):
    """ES 不可用时标题与正文都走 LIKE，合并后去重。"""

    async def down(*_args, **_kwargs):
        raise RuntimeError("ES 挂了")

    async def title_like(keyword: str, limit: int):
        assert (keyword, limit) == ("pnpm", 10)
        return [_row("a", "甲")]

    async def content_like(keyword: str, limit: int):
        assert (keyword, limit) == ("pnpm", 10)
        return [_row("a", "甲"), _row("d", "丁")]

    monkeypatch.setattr(conversation_index, "search_titles", down)
    monkeypatch.setattr(conversations_db, "list_by_title_like", title_like)
    monkeypatch.setattr(conversations_db, "list_by_content_like", content_like)

    rows = asyncio.run(conversations.list_conversations(10, "pnpm", "title_and_content"))

    assert [row["id"] for row in rows] == ["a", "d"]
    assert "snippet" not in rows[0]

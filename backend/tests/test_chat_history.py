"""搜历史会话：ES 查询的范围过滤、回表排序，以及工具结果的排版与空态。"""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from kb.chat.db import message_index
from kb.chat.db import messages as messages_db
from kb.common.config import settings
from kb.common.errors import Rejected


class _FakeResp:
    """ES 响应替身：只实现 raise_for_status 与 json 两个方法。"""

    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def _es(pairs: list[tuple[int, float]]) -> _FakeResp:
    return _FakeResp(
        {
            "hits": {
                "total": {"value": len(pairs), "relation": "eq"},
                "hits": [{"_score": score, "_source": {"message_id": mid}} for mid, score in pairs],
            }
        }
    )


def _hit(message_id: int, *, content: str = "正文", created_at: float = 1_700_000_000_000):
    return message_index.HistoryHit(
        message_id=message_id,
        conversation_id="c2",
        conversation_title="排障记录",
        role="user",
        content=content,
        created_at=created_at,
    )


def test_session_scope_filters_to_compressed_history(monkeypatch):
    """本会话检索只看摘要水位之前：上下文里已有的消息不再返回。"""
    captured: dict = {}

    async def fake_client():
        return object()

    async def fake_request(_client, _method, _url, **kwargs):
        captured["body"] = kwargs["json"]
        return _es([])

    async def fake_load(_ids):
        return {}

    monkeypatch.setattr(message_index.es, "get_client", fake_client)
    monkeypatch.setattr(message_index.es, "request", fake_request)
    monkeypatch.setattr(message_index, "_load", fake_load)

    asyncio.run(message_index.search("pnpm", conversation_id="c1", before_id=42, limit=5))

    bool_query = captured["body"]["query"]["bool"]
    assert {"term": {"conversation_id": "c1"}} in bool_query["filter"]
    assert {"range": {"message_id": {"lte": 42}}} in bool_query["filter"]
    assert bool_query["must_not"] == []
    assert {"match": {"content": {"query": "pnpm"}}} in bool_query["must"]


def test_cross_session_scope_excludes_current(monkeypatch):
    captured: dict = {}

    async def fake_client():
        return object()

    async def fake_request(_client, _method, _url, **kwargs):
        captured["body"] = kwargs["json"]
        return _es([])

    monkeypatch.setattr(message_index.es, "get_client", fake_client)
    monkeypatch.setattr(message_index.es, "request", fake_request)

    found = asyncio.run(message_index.search("merge queue", exclude_conversation_id="c1", limit=5))

    assert found.hits == []
    bool_query = captured["body"]["query"]["bool"]
    assert bool_query["must_not"] == [{"term": {"conversation_id": "c1"}}]
    assert bool_query["filter"] == []


def test_search_orders_by_score_then_pg_time(monkeypatch):
    """同分时新的在前，时间取 PG 的 created_at，不看 ES 与写入时间。"""

    async def fake_search_ids(_query, **_kwargs):
        return [(1, 2.0), (2, 2.0), (3, 1.0)], 3

    async def fake_load(ids):
        assert ids == [1, 2, 3]
        return {
            1: _hit(1, created_at=100),
            2: _hit(2, created_at=900),
            3: _hit(3, created_at=999),
        }

    monkeypatch.setattr(message_index, "_search_ids", fake_search_ids)
    monkeypatch.setattr(message_index, "_load", fake_load)
    monkeypatch.setattr(settings, "history_rerank_enabled", False)

    found = asyncio.run(message_index.search("x", conversation_id="c1", before_id=9, limit=5))

    assert [hit.message_id for hit in found.hits] == [2, 1, 3]
    assert found.total == 3


def test_load_drops_rows_missing_in_pg(monkeypatch):
    """ES 残留（编辑重发、删会话）回表查不到就跳过，不把幽灵消息给模型。"""

    async def fake_search_ids(_query, **_kwargs):
        return [(1, 2.0), (2, 1.0)], 2

    async def fake_load(_ids):
        return {2: _hit(2)}

    monkeypatch.setattr(message_index, "_search_ids", fake_search_ids)
    monkeypatch.setattr(message_index, "_load", fake_load)
    monkeypatch.setattr(settings, "history_rerank_enabled", False)

    found = asyncio.run(message_index.search("x", conversation_id="c1", before_id=9, limit=5))

    assert [hit.message_id for hit in found.hits] == [2]


def test_rerank_reorders_candidates_with_time_and_role_prefix(monkeypatch):
    """BM25 排在后面的命中，rerank 能按「跟问题更相关」提上来。"""

    async def fake_search_ids(_query, **_kwargs):
        return [(1, 2.0), (2, 1.0)], 2

    async def fake_load(_ids):
        return {1: _hit(1, content="随便聊聊"), 2: _hit(2, content="导出报表报了 137 退出码")}

    captured: dict = {}

    async def fake_rerank(_query, docs, _top_n):
        captured["docs"] = docs
        return [(1, 0.91), (0, 0.1)]

    monkeypatch.setattr(message_index, "_search_ids", fake_search_ids)
    monkeypatch.setattr(message_index, "_load", fake_load)
    monkeypatch.setattr(message_index.providers, "rerank", fake_rerank)
    monkeypatch.setattr(settings, "history_rerank_enabled", True)
    monkeypatch.setattr(settings, "history_rerank_min_candidates", 2)

    found = asyncio.run(message_index.search("退出码", conversation_id="c2", before_id=9, limit=1))

    assert [hit.message_id for hit in found.hits] == [2]
    # 候选文本带时间与角色：「上次说的」这类指代才有判断依据
    assert captured["docs"][0].startswith("[")
    assert "用户" in captured["docs"][0]
    assert "137" in captured["docs"][1]


def test_rerank_failure_falls_back_to_bm25_order(monkeypatch):
    """rerank 超时/不可用时退回 BM25 顺序，检索本身不能因此失败。"""

    async def fake_search_ids(_query, **_kwargs):
        return [(1, 2.0), (2, 1.0)], 2

    async def fake_load(_ids):
        return {1: _hit(1), 2: _hit(2)}

    async def broken_rerank(*_args, **_kwargs):
        raise RuntimeError("rerank 超时")

    monkeypatch.setattr(message_index, "_search_ids", fake_search_ids)
    monkeypatch.setattr(message_index, "_load", fake_load)
    monkeypatch.setattr(message_index.providers, "rerank", broken_rerank)
    monkeypatch.setattr(settings, "history_rerank_enabled", True)
    monkeypatch.setattr(settings, "history_rerank_min_candidates", 2)

    found = asyncio.run(message_index.search("x", conversation_id="c2", before_id=9, limit=1))

    assert [hit.message_id for hit in found.hits] == [1]


def test_rerank_skipped_when_disabled(monkeypatch):
    async def fake_search_ids(_query, **_kwargs):
        return [(1, 2.0), (2, 1.0)], 2

    async def fake_load(_ids):
        return {1: _hit(1), 2: _hit(2)}

    async def never_called(*_args, **_kwargs):
        raise AssertionError("关闭后不该调用 rerank")

    monkeypatch.setattr(message_index, "_search_ids", fake_search_ids)
    monkeypatch.setattr(message_index, "_load", fake_load)
    monkeypatch.setattr(message_index.providers, "rerank", never_called)
    monkeypatch.setattr(settings, "history_rerank_enabled", False)

    found = asyncio.run(message_index.search("x", conversation_id="c2", before_id=9, limit=1))

    assert [hit.message_id for hit in found.hits] == [1]


def test_search_conversations_dedupes_by_conversation(monkeypatch):
    """同一会话命中多条消息时只留最高分那条，片段关掉高亮标记。"""
    captured: dict = {}

    async def fake_client():
        return object()

    async def fake_request(_client, _method, _url, **kwargs):
        captured["body"] = kwargs["json"]
        return _FakeResp(
            {
                "hits": {
                    "hits": [
                        {
                            "_source": {"conversation_id": "c1"},
                            "highlight": {"content": ["\u0001统一用 pnpm\u0002，别用 npm"]},
                        },
                        {"_source": {"conversation_id": "c1"}, "highlight": {"content": ["重复"]}},
                        {"_source": {"conversation_id": "c2"}, "highlight": {}},
                    ]
                }
            }
        )

    monkeypatch.setattr(message_index.es, "get_client", fake_client)
    monkeypatch.setattr(message_index.es, "request", fake_request)

    found = asyncio.run(message_index.search_conversations("pnpm", 5))

    # 命中标记要原样带出去：前端按这一对控制字符切分渲染高亮
    assert found == [("c1", "\u0001统一用 pnpm\u0002，别用 npm"), ("c2", "")]
    # 多取一些候选：同一会话可能命中多条，去重后还要够 limit 个会话
    assert captured["body"]["size"] == 25
    fields = captured["body"]["highlight"]["fields"]["content"]
    assert fields["pre_tags"] == ["\u0001"]
    assert fields["post_tags"] == ["\u0002"]


def test_remove_messages_targets_deleted_ids_and_includes_unseen_writes(monkeypatch):
    calls: list[dict] = []

    async def fake_delete(index, query, *, include_unrefreshed=False):
        calls.append({"index": index, "query": query, "include_unrefreshed": include_unrefreshed})

    monkeypatch.setattr(message_index.es, "delete_by_query", fake_delete)

    asyncio.run(message_index.remove_messages([42, 43]))

    assert calls[0]["include_unrefreshed"] is True
    assert calls[0]["query"] == {"terms": {"message_id": [42, 43]}}


def test_remove_message_targets_single_id(monkeypatch):
    calls: list[dict] = []

    async def fake_delete(index, query, *, include_unrefreshed=False):
        assert include_unrefreshed
        calls.append({"query": query})

    monkeypatch.setattr(message_index.es, "delete_by_query", fake_delete)

    asyncio.run(message_index.remove_message(7))

    assert calls[0]["query"] == {"term": {"message_id": 7}}


def test_index_cleanup_never_breaks_the_write_path(monkeypatch):
    """索引是派生数据：清理失败只能记日志，不能让编辑/重新生成跟着失败。"""

    async def boom(*_args, **_kwargs):
        raise RuntimeError("ES 挂了")

    monkeypatch.setattr(message_index.es, "delete_by_query", boom)

    asyncio.run(message_index.remove_messages([1]))
    asyncio.run(message_index.remove_message(1))


class _Conn:
    """模拟锁会话、确认最新提问、原子删除和插入。"""

    def __init__(self) -> None:
        self.scalar = AsyncMock(side_effect=["c1", 42, 101])
        self.scalars = AsyncMock(return_value=[42, 43])

    async def execute(self, _stmt: object) -> None:
        return None


@asynccontextmanager
async def _fake_begin():
    yield _Conn()


def test_replace_turn_clears_index_before_writing(monkeypatch):
    calls: list[tuple] = []

    async def fake_remove(message_ids: list[int]) -> None:
        calls.append(("remove", message_ids))

    async def fake_index(conv_id: str, message_id: int, role: str, content: str) -> None:
        calls.append(("index", message_id, role))

    monkeypatch.setattr(messages_db, "begin_conn", _fake_begin)
    monkeypatch.setattr(messages_db.message_index, "remove_messages", fake_remove)
    monkeypatch.setattr(messages_db.message_index, "index_message", fake_index)

    new_id = asyncio.run(messages_db.replace_turn("c1", 42, "新问题"))

    assert new_id == 101
    assert calls == [("remove", [42, 43]), ("index", 101, "user")]


def test_replace_turn_rechecks_target_before_deleting(monkeypatch):
    conn = _Conn()
    conn.scalar.side_effect = ["c1", 50]

    @asynccontextmanager
    async def begin():
        yield conn

    monkeypatch.setattr(messages_db, "begin_conn", begin)

    with pytest.raises(Rejected, match="会话已更新"):
        asyncio.run(messages_db.replace_turn("c1", 42, "新问题"))

    conn.scalars.assert_not_awaited()


def test_delete_message_clears_index(monkeypatch):
    """重新生成丢掉旧回答时，索引条目也要跟着删。"""
    removed: list[int] = []

    async def fake_remove(message_id: int) -> None:
        removed.append(message_id)

    monkeypatch.setattr(messages_db, "begin_conn", _fake_begin)
    monkeypatch.setattr(messages_db.message_index, "remove_message", fake_remove)

    asyncio.run(messages_db.delete_message(77))

    assert removed == [77]


def test_small_pool_skips_rerank(monkeypatch):
    """池子没到门槛就不精排：两条里挑一条不值得付一次模型调用。"""

    async def fake_search_ids(_query, **_kwargs):
        return [(1, 2.0), (2, 1.0)], 2

    async def fake_load(_ids):
        return {1: _hit(1), 2: _hit(2)}

    rerank = AsyncMock()

    monkeypatch.setattr(message_index, "_search_ids", fake_search_ids)
    monkeypatch.setattr(message_index, "_load", fake_load)
    monkeypatch.setattr(message_index.providers, "rerank", rerank)
    monkeypatch.setattr(settings, "history_rerank_enabled", True)
    monkeypatch.setattr(settings, "history_rerank_min_candidates", 6)

    found = asyncio.run(message_index.search("x", conversation_id="c1", before_id=9, limit=1))

    assert [hit.message_id for hit in found.hits] == [1]
    rerank.assert_not_awaited()

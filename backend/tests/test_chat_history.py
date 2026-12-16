"""搜历史会话：ES 查询的范围过滤、回表排序，以及工具结果的排版与空态。"""

import asyncio
import json
from contextlib import asynccontextmanager

from kb.chat.db import message_index
from kb.chat.db import messages as messages_db
from kb.chat.generation import tools
from kb.chat.generation.evidence import Citations
from kb.common.config import settings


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


def _history_tool(*, conv_id: str = "c1", summary_upto: int = 100):
    built = tools.build(Citations(), None, conv_id=conv_id, summary_upto=summary_upto)
    return built["search_history"]


def test_history_tool_formats_hits_without_citation_numbers(monkeypatch):
    """历史命中不占引用编号：它不是文档证据，混进引用面板会模糊「哪句来自资料」。"""

    async def fake_search(_query, **_kwargs):
        return message_index.HistorySearch([_hit(7, content="这个仓库统一用 pnpm，别用 npm")], 1)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(), json.dumps({"query": "pnpm", "scope": "all"})))

    assert "《排障记录》" in outcome.text
    assert "用户：" in outcome.text
    assert "统一用 pnpm" in outcome.text
    assert "[1]" not in outcome.text
    assert outcome.summary == "命中 1 条历史"


def test_history_tool_skips_es_when_nothing_compressed(monkeypatch):
    """还没压过就没有「上下文之外」的历史：直接说明，不白打一次 ES。"""
    calls: list[str] = []

    async def fake_search(query, **_kwargs):
        calls.append(query)
        return message_index.HistorySearch([], 0)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(summary_upto=0), json.dumps({"query": "pnpm"})))

    assert "还没有被压缩掉的历史" in outcome.text
    assert calls == []
    assert outcome.summary == "没有可搜的历史"


def test_history_tool_rejects_empty_query(monkeypatch):
    """空查询在 ES 里等价于 match_all，会把整段会话原文塞进 prompt。"""
    calls: list[str] = []

    async def fake_search(query, **_kwargs):
        calls.append(query)
        return message_index.HistorySearch([], 0)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(), json.dumps({"query": "   "})))

    assert "检索词为空" in outcome.text
    assert calls == []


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


def test_history_tool_states_limits_when_truncated(monkeypatch):
    """条数被上限截断、内容超出预算被截断，都要写清剩多少，别让模型以为原文缺失。"""
    long = "推荐过的书：" + "《某书》" * 2000

    async def fake_search(_query, **_kwargs):
        return message_index.HistorySearch([_hit(7, content=long)], 12)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(), json.dumps({"query": "推荐", "scope": "all"})))

    assert f"本条共 {len(long)} 字，已给到前" in outcome.text
    assert "只返回最相关的前 1 条；本次共命中 12 条消息" in outcome.text
    assert outcome.summary == "取前 1 条（共 12 条命中）"


def test_history_tool_omits_footer_when_complete(monkeypatch):
    """命中没被截断时不要画蛇添足地提「上限」。"""

    async def fake_search(_query, **_kwargs):
        return message_index.HistorySearch([_hit(7, content="短内容")], 1)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(), json.dumps({"query": "短内容"})))

    assert "只返回最相关的前" not in outcome.text
    assert "工具只返回前" not in outcome.text
    assert outcome.summary == "命中 1 条历史"


def test_history_tool_gives_full_text_when_budget_allows(monkeypatch):
    """总长放得下就给全文：单条不再有固定字数上限。"""
    long = "《某书》" * 400  # 1200 字，旧实现会在 800 处切掉

    async def fake_search(_query, **_kwargs):
        return message_index.HistorySearch([_hit(7, content=long)], 1)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(), json.dumps({"query": "某书"})))

    assert long in outcome.text
    assert "已给到前" not in outcome.text


def test_history_tool_shares_budget_across_long_hits(monkeypatch):
    """放不下时短的原样、长的均分：不让一条吃掉全部预算。"""
    short = "短消息"
    long_a = "A" * 5000
    long_b = "B" * 5000

    async def fake_search(_query, **_kwargs):
        return message_index.HistorySearch(
            [_hit(1, content=short), _hit(2, content=long_a), _hit(3, content=long_b)], 3
        )

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(), json.dumps({"query": "x"})))

    assert short in outcome.text
    # 两条长的被均分，各自拿到的字数接近，且都留下截断说明
    a_len = outcome.text.count("A")
    b_len = outcome.text.count("B")
    assert abs(a_len - b_len) <= 1
    assert 1000 < a_len < 5000
    assert len(outcome.text) <= settings.tool_max_chars + 200


def test_step_label_distinguishes_history_scopes():
    """轨迹标题按范围分开：界面上要能分清「翻本会话」和「搜别的会话」。"""
    assert tools.step_label("search_history", '{"query": "x", "scope": "session"}') == (
        "回顾本会话历史",
        "search_history_session",
    )
    assert tools.step_label("search_history", '{"query": "x", "scope": "all"}') == (
        "回顾其他会话",
        "search_history_all",
    )
    # 省略 scope 时按工具默认值 session 归类
    assert tools.step_label("search_history", '{"query": "x"}')[1] == "search_history_session"
    assert tools.step_label("search_knowledge", "{}") == ("检索知识库", "search_knowledge")


def test_history_tool_description_reflects_compaction():
    """描述跟着本轮压缩状态走：没压缩过就别让模型去搜 session。"""
    fresh = tools.build(Citations(), None, conv_id="c1", summary_upto=0)["search_history"]
    compacted = tools.build(Citations(), None, conv_id="c1", summary_upto=10)["search_history"]

    assert "还没有被压缩过" in (fresh.description or "")
    assert "已被压缩掉" in (compacted.description or "")


def test_remove_messages_clears_range_without_refresh(monkeypatch):
    """编辑重发要按区间清旧条目；顺带关掉强制刷新，省一次段合并。"""
    calls: list[dict] = []

    async def fake_delete(index, query, *, refresh=True):
        calls.append({"index": index, "query": query, "refresh": refresh})

    monkeypatch.setattr(message_index.es, "delete_by_query", fake_delete)

    asyncio.run(message_index.remove_messages("c1", 42))

    assert calls[0]["refresh"] is False
    filters = calls[0]["query"]["bool"]["filter"]
    assert {"term": {"conversation_id": "c1"}} in filters
    assert {"range": {"message_id": {"gte": 42}}} in filters


def test_remove_message_targets_single_id(monkeypatch):
    calls: list[dict] = []

    async def fake_delete(index, query, *, refresh=True):
        calls.append({"query": query})

    monkeypatch.setattr(message_index.es, "delete_by_query", fake_delete)

    asyncio.run(message_index.remove_message(7))

    assert calls[0]["query"] == {"term": {"message_id": 7}}


def test_index_cleanup_never_breaks_the_write_path(monkeypatch):
    """索引是派生数据：清理失败只能记日志，不能让编辑/重新生成跟着失败。"""

    async def boom(*_args, **_kwargs):
        raise RuntimeError("ES 挂了")

    monkeypatch.setattr(message_index.es, "delete_by_query", boom)

    asyncio.run(message_index.remove_messages("c1", 1))
    asyncio.run(message_index.remove_message(1))


class _Conn:
    """replace_turn / delete_message 只用到 execute 与 scalar 两个方法。"""

    async def execute(self, _stmt: object) -> None:
        return None

    async def scalar(self, _stmt: object) -> int:
        return 101


@asynccontextmanager
async def _fake_begin():
    yield _Conn()


def test_replace_turn_clears_index_before_writing(monkeypatch):
    """先清旧区间再写新条目：顺序反了会把刚写入的新消息一起删掉。"""
    calls: list[tuple] = []

    async def fake_remove(conv_id: str, from_id: int) -> None:
        calls.append(("remove", conv_id, from_id))

    async def fake_index(conv_id: str, message_id: int, role: str, content: str) -> None:
        calls.append(("index", message_id, role))

    monkeypatch.setattr(messages_db, "begin_conn", _fake_begin)
    monkeypatch.setattr(messages_db.message_index, "remove_messages", fake_remove)
    monkeypatch.setattr(messages_db.message_index, "index_message", fake_index)

    new_id = asyncio.run(messages_db.replace_turn("c1", 42, "新问题"))

    assert new_id == 101
    assert calls == [("remove", "c1", 42), ("index", 101, "user")]


def test_delete_message_clears_index(monkeypatch):
    """重新生成丢掉旧回答时，索引条目也要跟着删。"""
    removed: list[int] = []

    async def fake_remove(message_id: int) -> None:
        removed.append(message_id)

    monkeypatch.setattr(messages_db, "begin_conn", _fake_begin)
    monkeypatch.setattr(messages_db.message_index, "remove_message", fake_remove)

    asyncio.run(messages_db.delete_message(77))

    assert removed == [77]

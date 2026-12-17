import asyncio
import json

from kb.chat.db import message_index
from kb.chat.generation import agent, history_tool, tool_trace, tools
from kb.chat.generation.evidence import Citations
from kb.chat.utils import ChatRequest, Decision, Trace
from kb.common.config import settings


def _hit(message_id: int, *, content: str = "正文", created_at: float = 1_700_000_000_000):
    return message_index.HistoryHit(
        message_id=message_id,
        conversation_id="c2",
        conversation_title="排障记录",
        role="user",
        content=content,
        created_at=created_at,
    )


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
    """没有摘要边界时，无需查询本会话的已压缩原文。"""
    calls: list[str] = []

    async def fake_search(query, **_kwargs):
        calls.append(query)
        return message_index.HistorySearch([], 0)

    monkeypatch.setattr(message_index, "search", fake_search)

    outcome = asyncio.run(tools.run(_history_tool(summary_upto=0), json.dumps({"query": "pnpm"})))

    assert "还没有可检索的已压缩原文" in outcome.text
    assert calls == []
    assert outcome.summary == "没有可搜的历史"


def test_agent_keeps_history_tool_schema_stable_and_places_scope_hint_after_history(monkeypatch):
    requests = []
    history = [{"role": "user", "content": "较早提问"}, {"role": "assistant", "content": "答复"}]

    async def fake_model(messages, specs):
        requests.append((messages, specs))
        yield "content", "回答"

    monkeypatch.setattr(agent.providers, "stream_chat_with_tools", fake_model)

    async def run(summary_upto: int, allow_history: bool) -> None:
        turn = agent.Turn(
            "当前问题",
            history,
            Decision("kb", "测试", 1),
            ChatRequest("当前问题"),
            Trace(),
            Citations(),
            summary_upto=summary_upto,
            allow_history=allow_history,
        )
        async for _ in agent.stream(turn):
            pass

    asyncio.run(run(0, True))
    asyncio.run(run(100, True))
    asyncio.run(run(0, False))
    before, after, disabled = requests

    assert before[1] == after[1]
    assert before[0][:-2] == after[0][:-2]
    assert before[0][-1] == after[0][-1] == {"role": "user", "content": "当前问题"}
    hint = history_tool.UNCOMPRESSED_SCOPE_HINT
    assert hint in before[0][-2]["content"]
    assert "本会话的问题依据当前可见对话" in hint
    assert "仅在需要回查其他会话时" in hint and "scope=all" in hint
    assert all(hint not in message["content"] for message in after[0] + disabled[0])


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
    assert tool_trace.step_label("search_history", '{"query": "x", "scope": "session"}') == (
        "回顾本会话历史",
        "search_history_session",
    )
    assert tool_trace.step_label("search_history", '{"query": "x", "scope": "all"}') == (
        "回顾其他会话",
        "search_history_all",
    )
    # 省略 scope 时按工具默认值 session 归类
    assert tool_trace.step_label("search_history", '{"query": "x"}')[1] == "search_history_session"
    assert tool_trace.step_label("search_knowledge", "{}") == ("检索知识库", "search_knowledge")


def test_history_tool_keeps_full_text_at_budget_boundary(monkeypatch):
    hit = _hit(7, content="原文" * 100)
    full = f"{message_index.label(hit)}：\n{hit.content}"
    monkeypatch.setattr(settings, "tool_max_chars", len(full))

    assert history_tool._render(message_index.HistorySearch([hit], 1)) == full


def test_history_tool_respects_budget_when_headers_do_not_fit(monkeypatch):
    monkeypatch.setattr(settings, "tool_max_chars", 24)
    found = message_index.HistorySearch([_hit(7, content="原文" * 100)], 50)

    rendered = history_tool._render(found)

    assert "超出工具预算" in rendered
    assert len(rendered) <= 24

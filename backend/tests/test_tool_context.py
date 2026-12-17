import asyncio

import pytest

from kb.chat.generation import agent, tool_context, tools
from kb.chat.generation.evidence import Citations, format_web_hits
from kb.chat.generation.sufficiency import RetrievalFact
from kb.chat.utils import ChatRequest, Decision, Trace
from kb.common.config import settings
from kb.retrieval.types import Hit, SearchOutcome


def test_reference_and_retrieval_state_follow_the_delivered_body(monkeypatch):
    turn = agent.Turn("q", [], Decision("kb", "测试", 1), ChatRequest("q"), Trace(), Citations())
    existing = {"doc_id": "old", "snippet": "已有证据"}
    hit = Hit(7, "new", "测试资料", None, None, "长证据" * 40, None, 0.8)
    key = ("knowledge", "q", "6")
    turn.citations.add(existing)
    calls: list[str] = []

    async def search(query: str, *_args, **_kwargs) -> SearchOutcome:
        calls.append(query)
        return SearchOutcome([hit], "命中 1 段", reranked=True)

    monkeypatch.setattr(tools, "search_documents", search)
    tool = tools.build(turn.citations, None, turn.ledger, turn.memo)["search_knowledge"]
    args = '{"query":"q"}'

    async def run():
        omitted = await tool_context.run(turn, tool, args, "a", 0)
        assert not omitted.text and not calls
        truncated = await tool_context.run(turn, tool, args, "b", 30)
        assert truncated.text == tool_context.OMITTED
        assert turn.citations.items == [existing]
        assert not turn.memo.shown_hits and not turn.memo.results and not turn.ledger.facts
        delivered = await tool_context.run(turn, tool, args, "c", 300)
        assert "[2]" in delivered.text and hit.text in delivered.text
        assert [item["doc_id"] for item in turn.citations.items] == ["old", "new"]
        assert turn.memo.shown_hits == {7}
        assert key in turn.memo.results and len(turn.ledger.facts) == 1
        repeated = await tool_context.run(turn, tool, args, "d", 300)
        assert "沿用前面已给出的证据" in repeated.text
        assert hit.text not in repeated.text
        assert calls == ["q", "q"]

    asyncio.run(run())


def test_over_budget_web_results_do_not_get_citations(monkeypatch):
    monkeypatch.setattr(settings, "tool_max_chars", 60)
    page = {"title": "正常标题", "snippet": "短正文", "url": "https://example.com/1"}
    second = {**page, "snippet": "字" * 80, "url": "https://example.com/2"}
    citations = Citations()

    text, shown = format_web_hits([page, second], citations)

    assert shown == 1 and "[2]" not in text
    assert [item["url"] for item in citations.payload()] == [page["url"]]


def test_cancellation_does_not_publish_tool_evidence(monkeypatch):
    turn = agent.Turn("q", [], Decision("kb", "测试", 1), ChatRequest("q"), Trace(), Citations())

    async def cancelled(*_args):
        turn.citations.add({"doc_id": "doc", "snippet": "未送达"})
        turn.ledger.add(RetrievalFact("q", 1))
        raise asyncio.CancelledError

    monkeypatch.setattr(tool_context.tools, "run", cancelled)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tool_context.run(turn, None, "{}", "a", 300))

    assert not turn.citations.items and not turn.ledger.facts

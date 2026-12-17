import asyncio

import pytest
from langchain_core.tools import StructuredTool

from kb.chat.generation import agent, tool_context
from kb.chat.generation.evidence import Citations, format_web_hits
from kb.chat.generation.sufficiency import RetrievalFact
from kb.chat.utils import ChatRequest, Decision, Trace
from kb.common.config import settings


def test_reference_and_retrieval_state_follow_the_delivered_body():
    turn = agent.Turn("q", [], Decision("kb", "测试", 1), ChatRequest("q"), Trace(), Citations())
    existing = {"doc_id": "old", "snippet": "已有证据"}
    new_source = {"doc_id": "new", "snippet": "新事实"}
    key = ("knowledge", "q")
    turn.citations.add(existing)
    calls: list[str] = []

    async def search(query: str) -> tuple[str, str]:
        calls.append(query)
        index = turn.citations.add(new_source)
        text = f"[{index}] " + "长证据" * 40
        turn.memo.shown_hits.add(7)
        turn.memo.remember(key, text, 1, {7})
        turn.ledger.add(RetrievalFact(query, 1))
        return text, "命中 1 段"

    tool = StructuredTool.from_function(
        coroutine=search, description="测试检索", response_format="content_and_artifact"
    )
    args = '{"query":"q"}'

    async def run():
        omitted = await tool_context.run(turn, tool, args, "a", 0)
        assert not omitted.text and not calls
        truncated = await tool_context.run(turn, tool, args, "b", 30)
        assert truncated.text == tool_context.OMITTED
        assert turn.citations.items == [existing]
        assert not turn.memo.shown_hits and not turn.memo.results and not turn.ledger.facts
        delivered = await tool_context.run(turn, tool, args, "c", 300)
        assert delivered.text.startswith("[2]")
        assert turn.citations.items == [existing, new_source]
        assert turn.memo.shown_hits == {7}
        assert key in turn.memo.results and len(turn.ledger.facts) == 1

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

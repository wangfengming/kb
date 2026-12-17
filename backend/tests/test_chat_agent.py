import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from kb.chat.generation import agent, context, tool_context, tools
from kb.chat.generation.evidence import Citations
from kb.chat.generation.sufficiency import RetrievalFact
from kb.chat.utils import MODE_HINTS, ChatEvent, ChatRequest, Decision, Trace, estimate_tokens
from kb.common.config import settings


async def _fake_read(url: str) -> tuple[str, str]:
    return f"[1] 页面\n{url}", "页面（10 字）"


async def _fake_search(query: str, top_k: int = 6) -> tuple[str, str]:
    return f"[1] {query}/{top_k}", "命中 1 段"


def _read_tool() -> StructuredTool:
    return StructuredTool.from_function(
        coroutine=_fake_read,
        name="read_url",
        description="读取网页",
        response_format="content_and_artifact",
    )


def _search_tool() -> StructuredTool:
    return StructuredTool.from_function(
        coroutine=_fake_search,
        name="search_knowledge",
        description="检索知识库",
        response_format="content_and_artifact",
    )


def _turn(intent: str, message: str, web_mode: str = "off") -> agent.Turn:
    return agent.Turn(
        question=message,
        history=[],
        decision=Decision(intent, "测试", 1.0),
        request=ChatRequest(message=message, web_mode=web_mode),
        trace=Trace(),
        citations=Citations(),
    )


def test_trace_payload_tracks_running_step():
    """瞬时记录没有耗时，前端只能靠 running 区分「执行中」和「已完成」。"""
    trace = Trace()
    running = trace.add("thinking", "判断意图", running=True)
    trace.add("thinking", "补全追问", "现在看下呢 → 现在能确认吗？")

    steps = trace.payload()["steps"]
    assert [step["running"] for step in steps] == [True, False]

    running.finish(120)
    assert trace.payload()["steps"][0]["running"] is False
    assert trace.payload()["steps"][0]["duration_ms"] == 120


def test_tool_step_carries_tool_name():
    """轨迹要带上工具名：前端据此区分知识库、联网与历史检索的图标。"""
    trace = Trace()
    trace.add("tool", "检索知识库", "query=x", running=True, name="search_knowledge")

    assert trace.payload()["steps"][0]["name"] == "search_knowledge"


def test_trace_settle_clears_running_before_persist():
    """停止生成时可能还有步骤在跑，落库的轨迹不能把瞬时状态带进去。"""
    trace = Trace()
    trace.add("tool", "检索知识库", "正在执行…", running=True)

    trace.settle()

    assert trace.payload()["steps"][0]["running"] is False


def test_seed_messages_prefetches_url_through_tool(monkeypatch):
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test-key")
    turn = _turn("web", "看看 https://example.com/a", "auto")

    messages = asyncio.run(agent._seed_messages(turn, {"read_url": _read_tool()}))

    assert [item["role"] for item in messages] == ["system", "system", "user", "assistant", "tool"]
    # 第二段是模式提示：换意图只改这一句，前面的 system prompt 与历史仍能命中缓存
    assert messages[1]["content"] == MODE_HINTS["web"]
    assert messages[-1]["tool_call_id"] == "seed-read-url"
    assert "example.com/a" in messages[-1]["content"]
    assert turn.trace.steps[-1].title == "读取链接"


def test_run_tools_writes_call_id_and_artifact_summary():
    turn = _turn("kb", "q")
    messages: list[dict] = [{"role": "user", "content": "q"}]
    calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {
                "name": "search_knowledge",
                "arguments": json.dumps({"query": "制度", "top_k": 3}),
            },
        }
    ]

    async def collect() -> list[ChatEvent]:
        return [
            event
            async for event in agent._run_tools(
                turn, calls, messages, {"search_knowledge": _search_tool()}
            )
        ]

    events = asyncio.run(collect())
    assert [event.kind for event in events] == ["trace", "trace"]
    # 开始与结束各推一次：前端靠 running 判断这一行是否还在执行
    assert events[0].payload["steps"][-1]["running"] is True
    assert events[0].payload["steps"][-1]["duration_ms"] is None
    assert events[-1].payload["steps"][-1]["running"] is False
    assert messages[-1] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "[1] 制度/3",
    }
    assert turn.trace.steps[-1].detail == "query=制度，top_k=3\n命中 1 段"
    assert turn.trace.steps[-1].running is False
    assert turn.trace.steps[-1].duration_ms is not None


def test_run_tools_rolls_back_seen_hits_when_text_is_truncated(monkeypatch):
    """工具正文被上下文硬上限截断时，不能让后续检索误以为这些切片已展示。"""
    turn = _turn("kb", "q")

    async def fake_search(query: str) -> tuple[str, str]:
        turn.memo.shown_hits.add(1)
        return "正文" * 1000, "命中 1 段"

    tool = StructuredTool.from_function(
        coroutine=fake_search,
        name="search_knowledge",
        description="检索知识库",
        response_format="content_and_artifact",
    )
    calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "search_knowledge", "arguments": '{"query": "q"}'},
        }
    ]
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 100)
    monkeypatch.setattr(settings, "context_target_tokens", 30)

    async def collect() -> list[ChatEvent]:
        return [
            event
            async for event in agent._run_tools(
                turn, calls, [{"role": "user", "content": "q"}], {"search_knowledge": tool}
            )
        ]

    asyncio.run(collect())

    assert turn.memo.shown_hits == set()


def test_read_document_tool_reports_truncation(monkeypatch):
    """正文被截断时必须告诉模型，否则它会拿半篇断言“文档里没有”。"""
    row = SimpleNamespace(id="d1", name="简历.pdf", markdown="x" * 7000)

    async def fake_find(name: str, doc_ids: list[str] | None):
        return row

    monkeypatch.setattr(tools.documents_db, "find_markdown_by_name", fake_find)
    citations = Citations()
    tool = tools.build(citations, None)["read_document"]
    text, summary = asyncio.run(tool.coroutine("简历.pdf"))

    assert "共 7000 字" in text
    assert f"以下为前 {settings.tool_document_chars - 200} 字" in text
    assert summary == "《简历.pdf》（7000 字）"
    assert citations.items[0]["doc_name"] == "简历.pdf"


def test_read_document_tool_lists_names_when_missing(monkeypatch):
    async def no_match(name: str, doc_ids: list[str] | None):
        return None

    async def names(doc_ids: list[str] | None):
        return ["制度.pdf"]

    monkeypatch.setattr(tools.documents_db, "find_markdown_by_name", no_match)
    monkeypatch.setattr(tools.documents_db, "list_ready_names", names)
    tool = tools.build(Citations(), None)["read_document"]
    text, _ = asyncio.run(tool.coroutine("合同"))

    assert "可用文档" in text
    assert "制度.pdf" in text


def test_turn_tool_names_notes_kb_web_policy(monkeypatch):
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test")
    monkeypatch.setattr(settings, "kb_web_search_enabled", False)
    turn = agent.Turn(
        question="制度",
        history=[],
        decision=Decision("kb", "命中", 0.9),
        request=ChatRequest(message="制度", web_mode="auto"),
        trace=Trace(),
        citations=Citations(),
    )

    names = agent._turn_tool_names(turn)

    assert "search_knowledge" in names
    assert "web_search" not in names
    assert any(step.title == "工具策略" for step in turn.trace.steps)


def test_sufficiency_hint_goes_after_tool_results():
    """检索 0 命中时，代码追加尾部提示并留下轨迹，不再只靠提示词叮嘱。"""
    turn = _turn("kb", "住宿标准是多少")
    turn.decision.sub_questions = ["住宿标准", "报销时限"]
    turn.ledger.add(RetrievalFact(query="住宿标准", hits=0))
    messages: list[dict] = [{"role": "tool", "tool_call_id": "call_1", "content": "没有命中"}]

    assert agent._note_sufficiency(turn, messages, 0, is_final=False) is True
    assert messages[-1]["role"] == "system"
    assert "换实体" in messages[-1]["content"]
    assert turn.trace.steps[-1].title == "检索充分性"


def test_last_round_asks_model_to_name_the_gap():
    turn = _turn("kb", "住宿标准是多少")
    turn.ledger.add(RetrievalFact(query="住宿标准", hits=0))
    messages: list[dict] = []

    assert agent._note_sufficiency(turn, messages, 0, is_final=True) is True
    assert turn.trace.steps[-1].title == "证据不足"
    assert "明确说明缺哪一部分" in messages[-1]["content"]


def test_stream_accumulates_usage_from_tool_rounds(monkeypatch):
    """工具调用轮的用量也要累计，不能只记最终回答那一轮。"""
    rounds: list[int] = []

    async def fake_stream(messages, specs, **kwargs):
        rounds.append(len(rounds) + 1)
        if len(rounds) == 1:
            yield ("usage", {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110})
            yield (
                "tool_calls",
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "search_knowledge", "arguments": '{"query": "制度"}'},
                    }
                ],
            )
            return
        yield ("usage", {"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220})
        yield ("content", "答")

    def fake_build(citations, doc_ids, ledger=None, memo=None, **_kwargs):
        return {"search_knowledge": _search_tool()}

    monkeypatch.setattr(agent.providers, "stream_chat_with_tools", fake_stream)
    monkeypatch.setattr(tools, "build", fake_build)
    turn = _turn("kb", "制度")

    async def drain() -> None:
        async for _ in agent.stream(turn):
            pass

    asyncio.run(drain())

    assert turn.usage["prompt_tokens"] == 300
    assert turn.usage["completion_tokens"] == 30
    assert turn.usage["total_tokens"] == 330


def test_same_gap_is_noted_once():
    """同一个原因只提示一次：重复的尾部消息不改变判断，只占上下文。"""
    turn = _turn("kb", "住宿标准是多少")
    turn.ledger.add(RetrievalFact(query="住宿标准", hits=0))
    messages: list[dict] = []

    assert agent._note_sufficiency(turn, messages, 0, is_final=False) is True
    assert agent._note_sufficiency(turn, messages, 0, is_final=False) is False
    assert len(messages) == 1


def test_final_hint_fires_after_retry_hint():
    """同一条原因在最后一步换成「说明缺口」：标题不同，仍要提示一次。"""
    turn = _turn("kb", "住宿标准是多少")
    turn.ledger.add(RetrievalFact(query="住宿标准", hits=0))
    messages: list[dict] = []

    assert agent._note_sufficiency(turn, messages, 0, is_final=False) is True
    assert agent._note_sufficiency(turn, messages, 0, is_final=True) is True
    assert turn.trace.steps[-1].title == "证据不足"


def test_terminal_round_says_tools_are_gone(monkeypatch):
    """最后一步收回工具：必须写进尾部，否则模型会把工具调用标记当正文吐给用户。"""
    rounds: list[list[dict]] = []

    async def fake_stream(messages, specs, **kwargs):
        rounds.append(list(messages))
        yield (
            "tool_calls",
            [
                {
                    "id": f"call_{len(rounds)}",
                    "type": "function",
                    "function": {"name": "search_knowledge", "arguments": '{"query": "住宿"}'},
                }
            ],
        )

    def fake_build(citations, doc_ids, ledger=None, memo=None, **_kwargs):
        return {"search_knowledge": _search_tool()}

    monkeypatch.setattr(agent.providers, "stream_chat_with_tools", fake_stream)
    monkeypatch.setattr(tools, "build", fake_build)
    monkeypatch.setattr(settings, "agent_max_steps", 3)
    turn = _turn("kb", "住宿标准是多少")

    async def drain() -> None:
        async for _ in agent.stream(turn):
            pass

    asyncio.run(drain())

    assert len(rounds) == 3
    assert rounds[-1][-1]["role"] == "system"
    assert "已没有可用工具" in rounds[-1][-1]["content"]
    assert len([step for step in turn.trace.steps if step.kind == "tool"]) == 2


def test_disabled_web_tool_is_rejected_at_execution(monkeypatch):
    rounds: list[list[dict]] = []

    async def fake_stream(messages, specs):
        rounds.append(list(messages))
        if len(rounds) > 1:
            yield "content", "按现有资料回答。"
            return
        assert {spec["function"]["name"] for spec in specs} == {"search_knowledge"}
        yield "tool_calls", [{"id": "c1", "function": {"name": "read_url", "arguments": "{}"}}]

    monkeypatch.setattr(agent.providers, "stream_chat_with_tools", fake_stream)
    monkeypatch.setattr(
        tools,
        "build",
        lambda *_args, **_kw: {"search_knowledge": _search_tool(), "read_url": _read_tool()},
    )
    turn = _turn("kb", "住宿标准是多少")

    async def drain() -> None:
        async for _ in agent.stream(turn):
            pass

    asyncio.run(drain())

    assert rounds[1][-1]["content"].startswith("未知工具")
    assert turn.decision.intent == "kb"


@pytest.mark.parametrize("remaining", [-5, 0, 1, 25])
def test_tool_result_respects_remaining_estimated_tokens(monkeypatch, remaining):
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 100)
    monkeypatch.setattr(settings, "context_target_tokens", 25)
    messages = [{"content": "史" * (75 - remaining)}]

    text = context.fit_text("中英 ABC def " * 40, tool_context.remaining_tokens(messages))

    assert estimate_tokens(text) <= max(0, remaining)
    if remaining == 25:
        assert text.endswith("（内容过长，已截断）")

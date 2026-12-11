import asyncio
import json

from langchain_core.tools import StructuredTool

from kb.chat import agent
from kb.chat.tools import Citations
from kb.chat.utils import MODE_HINTS, ChatRequest, Decision, Trace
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

    async def collect() -> list[str]:
        return [
            event.kind
            async for event in agent._run_tools(
                turn, calls, messages, {"search_knowledge": _search_tool()}
            )
        ]

    assert asyncio.run(collect()) == ["trace", "trace"]
    assert messages[-1] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "[1] 制度/3",
    }
    assert turn.trace.steps[-1].detail == "query=制度，top_k=3\n命中 1 段"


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

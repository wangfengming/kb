import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from kb.chat.generation.intent import IntentResult
from kb.chat.service import chat as service
from kb.chat.utils import ChatEvent, ChatRequest, Decision, Trace, format_user_context, tool_names
from kb.common.config import settings
from kb.memory.service import Memory


async def _collect(events):
    """把流式事件收成列表，便于按顺序断言。"""
    return [event async for event in events]


def test_rule_decision_short_circuits_greeting_and_url(monkeypatch):
    assert service._rule_decision("你好", "off").intent == "chat"
    # 读链接也要出网：off 时不能留下 web 路由却没有任何工具的空转
    assert service._rule_decision("看下 https://example.com", "off").intent == "chat"
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test")
    assert service._rule_decision("看下 https://example.com", "auto").intent == "web"
    assert service._rule_decision("住宿标准", "off") is None


def test_decision_from_intent_falls_back_web_to_kb_when_offline():
    result = IntentResult(
        intent="web",
        confidence=0.9,
        reason="公开信息",
        is_question=True,
        multi_hop=False,
        memory_candidate=False,
        standalone_question="今天有什么新闻？",
    )
    decision = service._decision_from_intent(result, "off")
    assert decision.intent == "kb"
    assert "联网未开启" in decision.reason


def test_decision_from_intent_is_kb_first_when_web_fallback_enabled(monkeypatch):
    """公开作品也可能在库里：联网可用时也先走 kb，由模型决定要不要补查。"""
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test")
    monkeypatch.setattr(settings, "kb_web_search_enabled", True)
    result = IntentResult(
        intent="web",
        confidence=0.9,
        reason="公开文学作品人物结局",
        is_question=True,
        multi_hop=False,
        memory_candidate=False,
        standalone_question="银角大王最后结果怎么样了？",
    )

    decision = service._decision_from_intent(result, "auto")

    assert decision.intent == "kb"
    assert "知识库优先" in decision.reason


def test_decision_from_intent_keeps_web_when_kb_cannot_search_web(monkeypatch):
    """关掉知识库联网补查时，web 意图仍走纯联网工具。"""
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test")
    monkeypatch.setattr(settings, "kb_web_search_enabled", False)
    result = IntentResult(
        intent="web",
        confidence=0.9,
        reason="实时天气",
        is_question=True,
        multi_hop=False,
        memory_candidate=False,
        standalone_question="今天北京的天气怎么样？",
    )

    decision = service._decision_from_intent(result, "auto")

    assert decision.intent == "web"


def test_allow_tools_is_always_on_but_chat_only_gets_history():
    """agentic 下工具全开；闲聊只有历史检索，既不能查库也不能联网。"""
    assert service._allow_tools(Decision("kb", "内部资料", 0.9))
    assert service._allow_tools(Decision("web", "联网", 1.0))
    assert service._allow_tools(Decision("chat", "闲聊", 0.9))
    assert tool_names("chat", "auto") == ["search_history"]
    assert "search_knowledge" not in tool_names("chat", "auto")


@pytest.mark.parametrize(
    ("message", "intent", "candidate", "regenerate", "include_memory", "starts_extraction"),
    [
        ("这次回答不要用表格，差旅标准是多少？", "kb", False, False, True, False),
        ("今天出差住汉庭。", "chat", False, False, True, False),
        ("默认先给结论，差旅标准是多少？", "kb", True, False, True, True),
        ("默认先给结论，差旅标准是多少？", "kb", True, True, True, False),
        ("以后回答先给结论。", None, None, False, True, False),
        ("请你用表格总结 https://example.com", "kb", True, False, True, False),
        ("默认先给结论，差旅标准是多少？", "kb", True, False, False, False),
    ],
    ids=["临时要求", "闲聊陈述", "偏好加提问", "重新生成", "分类失败", "链接短路", "评测禁用记忆"],
)
def test_stream_reply_starts_memory_only_for_model_candidates(
    monkeypatch, message, intent, candidate, regenerate, include_memory, starts_extraction
):
    async def fake_stream(turn):
        turn.reply.parts.append("好的")
        yield ChatEvent("token", {"text": "好的"})

    result = None
    if intent is not None:
        result = IntentResult(
            intent=intent,
            confidence=0.9,
            reason="测试意图",
            is_question=intent == "kb",
            multi_hop=False,
            memory_candidate=candidate,
            standalone_question=message,
        )
    start_memory = Mock(return_value=None)
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(
        service.conversations, "ensure_conversation", AsyncMock(return_value=("c1", False))
    )
    monkeypatch.setattr(
        service.conversations_db, "load_context_state", AsyncMock(return_value=("", 0, []))
    )
    monkeypatch.setattr(service.context_service, "plan_compaction", AsyncMock(return_value=None))
    monkeypatch.setattr(service.db, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(service.db, "add_user_message", AsyncMock(return_value=9))
    monkeypatch.setattr(service.db, "last_answer_id", AsyncMock(return_value=None))
    monkeypatch.setattr(
        service.intent_service, "classify_intent", AsyncMock(return_value=(result, {}))
    )
    monkeypatch.setattr(service, "embed_query", AsyncMock(return_value=None))
    monkeypatch.setattr(service.memory_service, "all_map", AsyncMock(return_value={}))
    monkeypatch.setattr(service.memory_service, "recall_with_vector", AsyncMock(return_value=[]))
    monkeypatch.setattr(service, "_start_memory", start_memory)
    monkeypatch.setattr(service.agent, "stream", fake_stream)
    monkeypatch.setattr(service, "persist_turn", AsyncMock())
    monkeypatch.setattr(service.usage_service, "snapshot", AsyncMock(return_value=None))

    events = asyncio.run(
        _collect(
            service.stream_reply(
                ChatRequest(message=message, regenerate=regenerate),
                is_evaluation=not include_memory,
            )
        )
    )

    assert events[-1].kind == "done"
    if starts_extraction:
        start_memory.assert_called_once_with("c1", message, "（无）")
    else:
        start_memory.assert_not_called()
    if not include_memory:
        service.memory_service.all_map.assert_not_awaited()
        service.memory_service.recall_with_vector.assert_not_awaited()


def test_memory_sync_records_ids_and_renders_current_values(monkeypatch):
    """会话只记记忆 id；块用当前值渲染，库里删除的 id 自动跳过。"""
    calls: list[list[str]] = []

    async def fake_add(conv_id: str, memory_ids: list[str], alive: set[str]) -> list[str]:
        calls.append(memory_ids)
        return sorted({"m1", *memory_ids} & alive)

    monkeypatch.setattr(service.conversations_db, "add_memory_ids", fake_add)
    memory_map = {"m2": Memory("m2", "profile", "用户叫张三老师")}

    block = asyncio.run(
        service._sync_memory_context(
            "conv", [Memory("m2", "profile", "用户叫张三")], [], memory_map
        )
    )

    # 只把本轮新召回的 id 交给合并，旧 id 由库里那一行负责累积
    assert calls == [["m2"]]
    # 用库里的当前值，不是召回那一刻的快照值
    assert "张三老师" in block
    # 库里已经没有的 id 渲染时直接跳过
    assert "m1" not in block


def test_memory_sync_skips_db_when_nothing_recalled(monkeypatch):
    """没召回新记忆就不碰库，直接用会话里已有的 id 渲染。"""
    called = False

    async def fake_add(conv_id: str, memory_ids: list[str], alive: set[str]) -> list[str]:
        nonlocal called
        called = True
        return memory_ids

    monkeypatch.setattr(service.conversations_db, "add_memory_ids", fake_add)
    item = Memory("m1", "preference", "用户希望先看结论")

    block = asyncio.run(service._sync_memory_context("conv", [], ["m1"], {"m1": item}))

    assert called is False
    assert "用户希望先看结论" in block


def test_memory_sync_prunes_ids_missing_from_library(monkeypatch):
    """记忆库里已删除的 id 不再留在会话里；这一轮没召回也要清一次。"""
    seen: list[list[str]] = []

    async def fake_add(conv_id: str, memory_ids: list[str], alive: set[str]) -> list[str]:
        seen.append(sorted(alive))
        return sorted(({"m1", "gone"} & alive) | set(memory_ids))

    monkeypatch.setattr(service.conversations_db, "add_memory_ids", fake_add)
    item = Memory("m1", "preference", "用户希望先看结论")

    block = asyncio.run(service._sync_memory_context("conv", [], ["m1", "gone"], {"m1": item}))

    assert seen == [["m1"]]
    assert "用户希望先看结论" in block


def test_memory_sync_keeps_ids_when_memory_unavailable(monkeypatch):
    """读不到记忆库时不清空已记录的 id：一次抖动不能把记忆列表抹掉。"""
    called = False

    async def fake_add(conv_id: str, memory_ids: list[str], alive: set[str]) -> list[str]:
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(service.conversations_db, "add_memory_ids", fake_add)

    block = asyncio.run(service._sync_memory_context("conv", [], ["m1"], None))

    assert called is False
    assert block == ""


def test_memory_map_degrades_when_library_fails(monkeypatch):
    """记忆库读失败只是本轮没有记忆，不能把整轮回答带崩。"""

    async def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(service.memory_service, "all_map", boom)

    assert asyncio.run(service._memory_map()) is None


def test_memory_context_keeps_user_lines_only():
    history = [
        {"role": "user", "content": "我喜欢看小说", "route": None},
        {"role": "assistant", "content": "文档里的内容", "route": "kb"},
    ]
    context = format_user_context(history)
    assert "我喜欢看小说" in context
    assert "文档里的内容" not in context


class _DoneTask:
    def __init__(self, result: tuple[int, int]) -> None:
        self._result = result

    def done(self) -> bool:
        return True

    def cancelled(self) -> bool:
        return False

    def result(self) -> tuple[int, int]:
        return self._result


def test_memory_step_reports_saved_count():
    trace = Trace()
    service._settle_memory(_DoneTask((1, 0)), trace)  # type: ignore[arg-type]
    assert "新增 1 条" in (trace.steps[-1].detail or "")


def test_memory_step_says_pending_when_task_not_finished():
    class Pending:
        def done(self) -> bool:
            return False

    trace = Trace()
    service._settle_memory(Pending(), trace)  # type: ignore[arg-type]
    assert "后台整理中" in (trace.steps[-1].detail or "")


def test_memory_step_handles_cancelled_task():
    class Cancelled:
        def done(self) -> bool:
            return True

        def cancelled(self) -> bool:
            return True

    trace = Trace()
    service._settle_memory(Cancelled(), trace)  # type: ignore[arg-type]
    assert "已取消" in (trace.steps[-1].detail or "")


def test_remember_and_record_writes_usage(monkeypatch):
    """记忆抽取的模型调用也要进会话累计，不能只写记忆条数。"""
    recorded: list[tuple[str, dict]] = []

    async def fake_remember(
        message: str, conv_id: str, context: str, usage_out: dict | None = None
    ) -> tuple[int, int, dict]:
        usage = {"prompt_tokens": 10, "completion_tokens": 3}
        if usage_out is not None:
            usage_out.update(usage)
        return 1, 2, usage

    async def fake_record(conv_id: str, usage: dict) -> None:
        recorded.append((conv_id, usage))

    monkeypatch.setattr(service.memory_service, "remember_turn", fake_remember)
    monkeypatch.setattr(service.usage_service, "record", fake_record)

    assert asyncio.run(service._remember_and_record("c1", "问题", "上下文")) == (1, 2)
    assert recorded == [("c1", {"prompt_tokens": 10, "completion_tokens": 3})]


def test_remember_records_usage_even_when_write_fails(monkeypatch):
    """抽取成功、写记忆失败时，模型已经花了 token，用量仍要记。"""
    recorded: list[tuple[str, dict]] = []

    async def fake_remember(
        message: str, conv_id: str, context: str, usage_out: dict | None = None
    ) -> tuple[int, int, dict]:
        usage = {"prompt_tokens": 10, "completion_tokens": 3}
        if usage_out is not None:
            usage_out.update(usage)
        raise RuntimeError("写记忆失败")

    async def fake_record(conv_id: str, usage: dict) -> None:
        recorded.append((conv_id, usage))

    monkeypatch.setattr(service.memory_service, "remember_turn", fake_remember)
    monkeypatch.setattr(service.usage_service, "record", fake_record)

    with pytest.raises(RuntimeError):
        asyncio.run(service._remember_and_record("c1", "问题", "上下文"))
    assert recorded == [("c1", {"prompt_tokens": 10, "completion_tokens": 3})]

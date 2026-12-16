import asyncio
from types import SimpleNamespace

import pytest

from kb.chat.generation import context
from kb.chat.generation.intent import IntentResult
from kb.chat.service import chat as service
from kb.chat.utils import ChatEvent, ChatRequest, Decision, Trace, format_user_context, tool_names
from kb.common.config import settings
from kb.memory.service import Memory


async def _summarize_once(
    conv_id: str, summary: str, upto: int, memory_text: str
) -> tuple[str, int]:
    """与生产同一条路径：先取计划再执行，不需要压时原样返回。"""
    plan = await context.plan_compaction(conv_id, summary, upto, memory_text)
    if plan is None:
        return summary, upto
    return await context.run_compaction(plan, summary)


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


def _intent(multi_hop: bool) -> IntentResult:
    return IntentResult(
        intent="kb",
        confidence=0.9,
        reason="内部资料",
        is_question=True,
        multi_hop=multi_hop,
        memory_candidate=False,
        standalone_question="住宿标准是多少",
    )


def test_allow_tools_is_always_on_but_chat_only_gets_history():
    """agentic 下工具全开；闲聊只有历史检索，既不能查库也不能联网。"""
    assert service._allow_tools(Decision("kb", "内部资料", 0.9))
    assert service._allow_tools(Decision("web", "联网", 1.0))
    assert service._allow_tools(Decision("chat", "闲聊", 0.9))
    assert tool_names("chat", "auto") == ["search_history"]
    assert "search_knowledge" not in tool_names("chat", "auto")


def test_memory_candidate_prefers_semantic_flag():
    decision = Decision("kb", "命中", 0.7)
    message = "回答尽量用表格，差旅标准是多少"
    plain = _intent(False)

    assert not service._memory_candidate(decision, plain, message)
    assert service._memory_candidate(
        decision, plain.model_copy(update={"memory_candidate": True}), message
    )


def test_memory_candidate_falls_back_to_regex_and_chat_statement():
    decision = Decision("kb", "命中", 0.7)
    assert service._memory_candidate(decision, _intent(False), "记住，以后先给结论")

    chat = Decision("chat", "闲聊", 0.9)
    statement = _intent(False).model_copy(update={"intent": "chat", "is_question": False})
    assert service._memory_candidate(chat, statement, "我平时都住汉庭")
    assert not service._memory_candidate(chat, statement, "你好")

    # 规则短路（result=None）不猜用户是否在陈述，交给正则兜底
    assert not service._memory_candidate(Decision("web", "链接", 1.0), None, "看下这个 https://x")


def test_maybe_summarize_triggers_on_token_watermark(monkeypatch):
    # db 层返回 SQLAlchemy Row（属性访问），mock 对齐同一语义
    rows = [
        SimpleNamespace(
            id=index,
            role="user" if index % 2 else "assistant",
            content="内容" * 200,
        )
        for index in range(1, 7)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    async def fake_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
        assert "较早对话" in prompt
        return "较早对话的摘要"

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(context.providers, "complete_text", fake_text)
    # 压到低水位为止：尾部 2 条（800）+ 前 4 条（1600）刚好落到 800
    monkeypatch.setattr(settings, "context_low_watermark_tokens", 800)
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 10)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 10_000)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 1)
    monkeypatch.setattr(settings, "context_target_tokens", 100)
    monkeypatch.setattr(settings, "summary_max_chars", 100)

    result, upto = asyncio.run(_summarize_once("conv", "", 0, ""))
    assert result == "较早对话的摘要"
    # 最近 2 条保留原文，进入摘要的最后一条是 id=4
    assert upto == 4
    assert saved == {"summary": "较早对话的摘要", "upto": 4}


def test_maybe_summarize_ignores_many_short_turns(monkeypatch):
    rows = [
        SimpleNamespace(id=index, role="user" if index % 2 else "assistant", content="短")
        for index in range(1, 21)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 1)

    result, upto = asyncio.run(_summarize_once("conv", "", 0, ""))

    assert (result, upto) == ("", 0)
    assert saved == {}


def test_maybe_summarize_fires_when_retained_window_is_saturated(monkeypatch):
    """消息窗口读满时必须压：窗口外的更早消息已经看不到，只按 token 判断会永远漏掉它们。"""
    rows = [
        SimpleNamespace(id=index, role="user" if index % 2 else "assistant", content="短")
        for index in range(1, context.db.HISTORY_LIMIT + 1)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    async def fake_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
        return "较早对话的摘要"

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(context.providers, "complete_text", fake_text)
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 2)
    monkeypatch.setattr(settings, "summary_min_new_turns", 99)
    monkeypatch.setattr(settings, "context_low_watermark_tokens", 4)
    monkeypatch.setattr(settings, "summary_max_chars", 100)
    # token 远低于水位：不靠"窗口读满"这条规则就不会触发
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 10**9)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 10**9)

    result, upto = asyncio.run(_summarize_once("conv", "", 0, ""))

    assert result == "较早对话的摘要"
    # 短消息也要压到低水位：尾部 4 条留下，其余全部压掉
    assert upto == context.db.HISTORY_LIMIT - 4


def test_maybe_summarize_stops_at_input_budget(monkeypatch):
    """单次摘要输入有上限：长消息吃到预算就停，剩下的等下次触发再压。"""
    rows = [
        SimpleNamespace(id=index, role="user" if index % 2 else "assistant", content="长" * 1000)
        for index in range(1, 11)
    ]

    async def fake_load(conv_id: str, upto: int):
        return rows

    saved: dict[str, object] = {}

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    async def fake_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
        return "较早对话的摘要"

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(context.providers, "complete_text", fake_text)
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 10)
    monkeypatch.setattr(settings, "context_low_watermark_tokens", 1)
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 0)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    # 每条 1000 token 进摘要，预算 1500 只放得下一条
    monkeypatch.setattr(settings, "summary_input_tokens", 1500)
    monkeypatch.setattr(settings, "summary_max_chars", 100)

    result, upto = asyncio.run(_summarize_once("conv", "", 0, ""))

    assert result == "较早对话的摘要"
    assert upto == 1
    assert saved["upto"] == 1


def test_maybe_summarize_counts_memory_block(monkeypatch):
    """记忆块压缩不掉但常驻上下文：它单独把水位顶过去时也必须触发压缩。"""
    rows = [
        SimpleNamespace(id=index, role="user" if index % 2 else "assistant", content="短")
        for index in range(1, 5)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    async def fake_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
        return "较早对话的摘要"

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(context.providers, "complete_text", fake_text)
    # 尾部 0 轮也要能压：rows[:-0] 会切成空列表，是这类边界最容易踩的写法
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 0)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    monkeypatch.setattr(settings, "context_low_watermark_tokens", 0)
    monkeypatch.setattr(settings, "summary_max_chars", 100)
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 50)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 10_000)
    monkeypatch.setattr(settings, "context_target_tokens", 100)

    # 对话本身只有 4 个字，够不上 50，不该触发
    assert asyncio.run(_summarize_once("conv", "", 0, "")) == ("", 0)
    assert saved == {}

    result, upto = asyncio.run(_summarize_once("conv", "", 0, "记忆" * 50))
    assert result == "较早对话的摘要"
    assert upto == 4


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


def test_compaction_emits_running_trace_step(monkeypatch):
    """压缩是生成前的同步慢调用：先推 running 轨迹，结束再补压了多少。"""

    async def ensure_conversation(*_args, **_kwargs):
        return "c1", False

    async def load_state(_conv_id: str):
        return "旧摘要", 99, []

    async def fake_plan(*_args, **_kwargs):
        rows = [SimpleNamespace(id=100), SimpleNamespace(id=101)]
        return context.Compaction("c1", rows, 99, 1234)

    async def fake_run(_plan, _summary: str):
        return "新摘要", 101

    async def load_history(*_args, **_kwargs):
        return []

    async def add_user_message(*_args, **_kwargs):
        return 9

    async def fake_stream(turn):
        turn.reply.parts.append("好的")
        turn.usage["total_tokens"] = 1
        if False:
            yield ChatEvent("token", {"text": ""})

    async def persist(*_args, **_kwargs):
        return None

    async def snapshot(_conv_id: str):
        return None

    monkeypatch.setattr(service.conversations, "ensure_conversation", ensure_conversation)
    monkeypatch.setattr(service.conversations_db, "load_context_state", load_state)
    monkeypatch.setattr(service.context_service, "plan_compaction", fake_plan)
    monkeypatch.setattr(service.context_service, "run_compaction", fake_run)
    monkeypatch.setattr(service.db, "load_history", load_history)
    monkeypatch.setattr(service.db, "add_user_message", add_user_message)
    monkeypatch.setattr(service.agent, "stream", fake_stream)
    monkeypatch.setattr(service, "persist_turn", persist)
    monkeypatch.setattr(service.usage_service, "snapshot", snapshot)

    events = asyncio.run(_collect(service.stream_reply(ChatRequest(message="你好"))))

    traces = [event.payload for event in events if event.kind == "trace"]
    # 第一条 trace 在压缩之前就推出去：界面能立刻显示「压缩中」，不用干等几十秒
    assert events[1].kind == "trace"
    assert traces[0]["steps"][0]["title"] == "压缩上下文"
    assert traces[0]["steps"][0]["running"] is True
    # 压缩不是模型工具调用，但也要带名字，前端用层叠图标和检索类工具区分开
    assert traces[0]["steps"][0]["name"] == "compact_history"
    # 压缩结束后同一轮再推的 trace 里，这一步已收尾并带上统计
    step = traces[-1]["steps"][0]
    assert step["running"] is False
    assert "2 条" in step["detail"]
    assert "1234 tokens" in step["detail"]

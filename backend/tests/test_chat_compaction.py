import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from kb.chat.generation import agent, context
from kb.chat.generation.evidence import Citations
from kb.chat.service import chat as service
from kb.chat.utils import ChatEvent, ChatRequest, Decision, Trace
from kb.common.config import Settings, settings
from kb.common.errors import ProviderError
from kb.providers import llm


@pytest.mark.parametrize(
    "override",
    [
        {"context_low_watermark_tokens": 0},
        {"context_low_watermark_tokens": 128_000},
        {"context_hard_ceiling_tokens": 64_000},
        {"context_hard_ceiling_tokens": 131_000},
        {"context_target_tokens": 0},
    ],
)
def test_settings_reject_conflicting_context_budgets(override):
    with pytest.raises(ValidationError, match="上下文") as failure:
        Settings(_env_file=None, deepseek_api_key="dummy", **override)

    assert "input_value=" not in str(failure.value)
    assert "dummy" not in str(failure.value)


def test_follow_up_can_read_early_details_before_and_after_compaction(monkeypatch):
    facts = ("仅限公开资料", "预算上限 730 元", "配色尚未确认")
    early_message = "请整理演示稿。" + "，".join(facts)
    question = "开头确认了什么，还有什么待确认？"
    save = AsyncMock()

    async def summarize(prompt, *_args, **_kwargs):
        assert "把用户明确提出、仍与任务有关的约束写成陈述句" in prompt
        assert early_message in prompt
        return "，".join(facts)

    monkeypatch.setattr(context.providers, "complete_text", summarize)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", save)

    async def prompts():
        turn = agent.Turn(
            question=question,
            history=[{"role": "user", "content": early_message}],
            decision=Decision("chat", "追问", 1.0),
            request=ChatRequest(question),
            trace=Trace(),
            citations=Citations(),
        )
        before = await agent._seed_messages(turn, {})
        rows = [SimpleNamespace(id=5, role="user", content=early_message)]
        turn.conversation_summary, turn.summary_upto = await context.run_compaction(
            context.Compaction("c1", rows, 50), ""
        )
        turn.history = []
        return before, await agent._seed_messages(turn, {})

    before, after = asyncio.run(prompts())
    for messages in (before, after):
        assert messages[-1]["content"] == question
        assert all(any(fact in message["content"] for message in messages) for fact in facts)
    assert "会话检查点" in after[1]["content"]
    save.assert_awaited_once_with("c1", "，".join(facts), 5)


async def _summarize_once(
    conv_id: str, summary: str, upto: int, memory_text: str
) -> tuple[str, int]:
    """与生产同一条路径：先取计划再执行，不需要压时原样返回。"""
    plan = await context.plan_compaction(conv_id, summary, upto, memory_text)
    if plan is None:
        return summary, upto
    return await context.run_compaction(plan, summary)


async def _collect(events: AsyncIterator[ChatEvent]) -> list[ChatEvent]:
    return [event async for event in events]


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

    async def fake_load(conv_id: str, upto: int, *, before_id: int | None = None):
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

    async def fake_load(conv_id: str, upto: int, *, before_id: int | None = None):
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

    async def fake_load(conv_id: str, upto: int, *, before_id: int | None = None):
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

    async def fake_load(conv_id: str, upto: int, *, before_id: int | None = None):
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

    async def fake_load(conv_id: str, upto: int, *, before_id: int | None = None):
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


def test_compaction_emits_running_trace_step(monkeypatch):
    """压缩是生成前的同步慢调用：先推 running 轨迹，结束再补压了多少。"""

    async def ensure_conversation(*_args, **_kwargs):
        return "c1", False

    async def load_state(_conv_id: str):
        return "旧摘要", 99, []

    async def fake_plan(*_args, **_kwargs):
        rows = [SimpleNamespace(id=100), SimpleNamespace(id=101)]
        return context.Compaction("c1", rows, 1234)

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


@pytest.mark.parametrize(
    ("model_text", "model_error", "save_error"),
    [
        ("", TimeoutError("模型超时"), None),
        (" \n ", None, None),
        ("超出限制的摘要" * 20, None, None),
        ("新摘要", None, RuntimeError("写入失败")),
    ],
    ids=["模型异常", "摘要为空", "摘要过长", "保存失败"],
)
@pytest.mark.parametrize("editing", [None, 103], ids=["普通提问", "编辑重发"])
def test_compaction_failure_aborts_reply(monkeypatch, model_text, model_error, save_error, editing):
    rows = [
        SimpleNamespace(id=100, role="user", content="待压缩提问"),
        SimpleNamespace(id=101, role="assistant", content="待压缩回答"),
    ]
    save_summary = AsyncMock(side_effect=save_error)
    load_history = AsyncMock()
    add_user_message = AsyncMock()
    replace_turn = AsyncMock()
    plan = AsyncMock(return_value=context.Compaction("c1", rows, 1234))
    monkeypatch.setattr(settings, "summary_max_chars", 100)
    monkeypatch.setattr(
        service.conversations, "ensure_conversation", AsyncMock(return_value=("c1", False))
    )
    monkeypatch.setattr(
        service.conversations_db, "load_context_state", AsyncMock(return_value=("旧摘要", 99, []))
    )
    monkeypatch.setattr(
        service.context_service,
        "plan_compaction",
        plan,
    )
    monkeypatch.setattr(
        context.providers,
        "complete_text",
        AsyncMock(return_value=model_text, side_effect=model_error),
    )
    monkeypatch.setattr(context.conversations_db, "save_summary_state", save_summary)
    monkeypatch.setattr(service.db, "load_history", load_history)
    monkeypatch.setattr(service.db, "add_user_message", add_user_message)
    monkeypatch.setattr(service.db, "replace_turn", replace_turn)

    events = asyncio.run(
        _collect(
            service.stream_reply(
                ChatRequest(message="你好", conversation_id="c1", edit_message_id=editing)
            )
        )
    )

    assert [event.kind for event in events] == ["session", "trace", "error"]
    assert events[1].payload["steps"][0]["running"] is True
    assert events[-1].payload == {"message": "上下文压缩失败"}
    if save_error is None:
        save_summary.assert_not_awaited()
    else:
        save_summary.assert_awaited_once_with("c1", "新摘要", 101)
    load_history.assert_not_awaited()
    add_user_message.assert_not_awaited()
    replace_turn.assert_not_awaited()
    plan.assert_awaited_once_with("c1", "旧摘要", 99, "", before_id=editing)


@pytest.mark.parametrize("reason", ["length", "content_filter"])
def test_compaction_model_rejects_partial_output(monkeypatch, reason):
    reply = SimpleNamespace(content="半截摘要", response_metadata={"finish_reason": reason})
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=reply))
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(llm, "chat_model", Mock(return_value=model))

    with pytest.raises(ProviderError, match="模型未完成文本生成"):
        asyncio.run(llm.complete_text("压缩会话"))

import asyncio

from kb.chat import service
from kb.chat.utils import Trace, format_user_context, is_question
from kb.common.service import providers
from kb.memory.service import Memory


def test_understand_includes_identity_and_accepts_standalone(monkeypatch):
    """跨会话记住姓名后，理解必须带上身份并采用补全后的问句。"""
    prompts: list[str] = []

    async def fake_complete_json(
        prompt: str, model: str | None = None, max_tokens: int = 64
    ) -> dict:
        prompts.append(prompt)
        return {
            "intent": "kb",
            "confidence": 0.9,
            "reason": "个人记录",
            "standalone_question": "王风鸣的转正记录现在能再核对一下吗",
        }

    monkeypatch.setattr(providers, "complete_json", fake_complete_json)
    step = Trace().add("thinking", "判断意图")
    result = asyncio.run(
        service._understand(
            "你现在再看下呢",
            [{"role": "user", "content": "我转正了吗", "route": None}],
            [Memory("1", "profile", "用户的名字是风鸣。")],
            "off",
            step,
        )
    )
    assert "用户的名字是风鸣" in prompts[0]
    assert result.question == "王风鸣的转正记录现在能再核对一下吗"
    assert result.rewritten
    assert result.decision.intent == "kb"


def test_understand_falls_back_when_standalone_empty(monkeypatch):
    async def fake_complete_json(
        prompt: str, model: str | None = None, max_tokens: int = 64
    ) -> dict:
        return {
            "intent": "chat",
            "confidence": 0.9,
            "reason": "偏好陈述",
            "standalone_question": "",
        }

    monkeypatch.setattr(providers, "complete_json", fake_complete_json)
    result = asyncio.run(
        service._understand("我喜欢吃板栗", [], [], "off", Trace().add("thinking", "判断意图"))
    )
    assert result.question == "我喜欢吃板栗"
    assert not result.rewritten


def test_understand_falls_back_when_model_returns_non_object(monkeypatch):
    async def fake_complete_json(
        prompt: str, model: str | None = None, max_tokens: int = 64
    ) -> list:
        return ["kb"]

    monkeypatch.setattr(providers, "complete_json", fake_complete_json)
    result = asyncio.run(
        service._understand("我转正了吗", [], [], "off", Trace().add("thinking", "判断意图"))
    )
    assert result.decision.intent == "kb"
    assert result.question == "我转正了吗"
    assert not result.rewritten


def test_understand_short_circuits_greeting_and_url():
    greeting = asyncio.run(
        service._understand("你好", [], [], "off", Trace().add("thinking", "判断意图"))
    )
    assert greeting.decision.intent == "chat"
    assert not greeting.rewritten

    link = asyncio.run(
        service._understand(
            "看下 https://example.com", [], [], "off", Trace().add("thinking", "判断意图")
        )
    )
    assert link.decision.intent == "web"
    assert link.question == "看下 https://example.com"


def test_statements_are_not_treated_as_questions():
    assert not is_question("我喜欢吃板栗")
    assert not is_question("我是风鸣")
    assert not is_question("我几乎每天都早起")
    assert is_question("我转正了没")
    assert is_question("那华东呢")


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

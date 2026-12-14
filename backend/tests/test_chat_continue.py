"""续写被停止的回答：只补生成缺的一段，不重跑意图与检索。"""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic import ValidationError

from kb.chat.api import ChatIn
from kb.chat.generation import agent
from kb.chat.generation.evidence import Citations
from kb.chat.service import chat as service
from kb.chat.service import continuation
from kb.chat.utils import ChatEvent, ChatRequest, Decision, Trace


async def _drain(events: AsyncIterator[ChatEvent]) -> list[ChatEvent]:
    return [event async for event in events]


def _answer() -> dict:
    return {
        "message_id": 9,
        "content": "前半段",
        "route": "kb",
        "sources": [{"index": 1, "source_type": "document", "doc_name": "手册"}],
        "trace": {
            "steps": [{"kind": "thinking", "title": "生成回答", "detail": None, "duration_ms": 100}]
        },
        "question_id": 8,
        "question": "制度是什么",
    }


def test_stream_continuation_puts_prior_as_assistant(monkeypatch):
    captured: dict = {}

    async def fake_round(turn: agent.Turn, messages: list[dict], specs):
        captured["messages"] = messages
        captured["specs"] = specs
        turn.reply.parts.append("后半段")
        yield ChatEvent("token", {"text": "后半段"})

    monkeypatch.setattr(agent, "_one_round", fake_round)
    turn = agent.Turn(
        question="制度是什么",
        history=[],
        decision=Decision("kb", "续写", 1.0),
        request=ChatRequest(message="", continue_message_id=9),
        trace=Trace(),
        citations=Citations(),
    )

    events = asyncio.run(_drain(agent.stream_continuation(turn, "前半段")))

    assert [event.kind for event in events] == ["token"]
    assert captured["specs"] is None
    assert captured["messages"][-3:] == [
        {"role": "user", "content": "制度是什么"},
        {"role": "assistant", "content": "前半段"},
        {"role": "user", "content": agent.CONTINUE_PROMPT},
    ]


def test_continue_reply_appends_delta_and_keeps_citations(monkeypatch):
    written: dict = {}

    async def load_answer(_conv_id: str, _message_id: int) -> dict:
        return _answer()

    async def load_state(_conv_id: str) -> tuple[str, int, list[str]]:
        return "", 0, []

    async def load_history(*_args, **_kwargs) -> list[dict]:
        return []

    async def append(message_id: int, delta: str, **kwargs) -> bool:
        written.update({"message_id": message_id, "delta": delta, **kwargs})
        return True

    async def snapshot(_conv_id: str) -> None:
        return None

    async def fake_stream(turn: agent.Turn, prior: str):
        assert prior == "前半段"
        turn.reply.parts.append("，后半段")
        turn.usage["total_tokens"] = 5
        yield ChatEvent("token", {"text": "，后半段"})

    monkeypatch.setattr(continuation.continuation_db, "load_continuable_answer", load_answer)
    monkeypatch.setattr(continuation.conversations_db, "load_context_state", load_state)
    monkeypatch.setattr(continuation.db, "load_history", load_history)
    monkeypatch.setattr(continuation.continuation_db, "append_answer", append)
    monkeypatch.setattr(continuation.usage_service, "snapshot", snapshot)
    monkeypatch.setattr(continuation.agent, "stream_continuation", fake_stream)

    events = asyncio.run(
        _drain(
            service.stream_reply(
                ChatRequest(message="", conversation_id="c1", continue_message_id=9)
            )
        )
    )

    assert events[0].kind == "session"
    assert events[-1].kind == "done"
    assert events[-1].payload["content"] == "前半段，后半段"
    assert events[-1].payload["message_id"] == 9
    assert written["message_id"] == 9
    assert written["delta"] == "，后半段"
    assert written["finished"] is True
    # 引用沿用原回答：重新 seeding 后还是同一个编号，不会因为续写新起一份
    meta = [event for event in events if event.kind == "meta"][-1].payload
    assert meta["sources"] == [{"index": 1, "source_type": "document", "doc_name": "手册"}]


def test_continue_reply_rejects_when_not_continuable(monkeypatch):
    async def load_answer(_conv_id: str, _message_id: int) -> None:
        return None

    monkeypatch.setattr(continuation.continuation_db, "load_continuable_answer", load_answer)

    events = asyncio.run(
        _drain(
            service.stream_reply(
                ChatRequest(message="", conversation_id="c1", continue_message_id=9)
            )
        )
    )

    assert [event.kind for event in events] == ["session", "error"]


def test_continue_reply_persists_partial_when_cancelled(monkeypatch):
    written: dict = {}

    async def load_answer(_conv_id: str, _message_id: int) -> dict:
        return _answer()

    async def load_state(_conv_id: str) -> tuple[str, int, list[str]]:
        return "", 0, []

    async def load_history(*_args, **_kwargs) -> list[dict]:
        return []

    async def fake_stream(turn: agent.Turn, _prior: str):
        turn.reply.parts.append("，没写完")
        raise asyncio.CancelledError
        yield  # pragma: no cover - 让函数保持异步生成器

    def persist(message_id: int, delta: str, turn: agent.Turn, started: float) -> None:
        written.update({"message_id": message_id, "delta": delta})

    monkeypatch.setattr(continuation.continuation_db, "load_continuable_answer", load_answer)
    monkeypatch.setattr(continuation.conversations_db, "load_context_state", load_state)
    monkeypatch.setattr(continuation.db, "load_history", load_history)
    monkeypatch.setattr(continuation.agent, "stream_continuation", fake_stream)
    monkeypatch.setattr(continuation, "persist_continuation", persist)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            _drain(
                service.stream_reply(
                    ChatRequest(message="", conversation_id="c1", continue_message_id=9)
                )
            )
        )

    assert written == {"message_id": 9, "delta": "，没写完"}


def test_chat_in_requires_message_without_continue():
    with pytest.raises(ValidationError):
        ChatIn(message="   ")


def test_chat_in_continue_requires_conversation():
    with pytest.raises(ValidationError):
        ChatIn(message="", continue_message_id=9)


def test_chat_in_continue_rejects_regenerate_combo():
    with pytest.raises(ValidationError):
        ChatIn(message="", conversation_id="c1", continue_message_id=9, regenerate=True)

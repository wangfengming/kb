import asyncio
from contextlib import aclosing
from unittest.mock import AsyncMock

import pytest
from anyio import CancelScope
from anyio.lowlevel import checkpoint

from kb.chat import api
from kb.chat.generation import agent
from kb.chat.generation.evidence import Citations
from kb.chat.service import chat
from kb.chat.service import persist as persistence
from kb.chat.utils import ChatEvent, ChatRequest, Decision, Trace


def test_regenerate_without_answer_keeps_previous_reply(monkeypatch):
    async def empty(turn):
        turn.reply.parts.append(" \n")
        yield ChatEvent("token", {"text": " \n"})

    persisted = AsyncMock()
    deleted = AsyncMock()
    monkeypatch.setattr(
        chat.conversations, "ensure_conversation", AsyncMock(return_value=("c1", False))
    )
    monkeypatch.setattr(
        chat.conversations_db, "load_context_state", AsyncMock(return_value=("", 0, []))
    )
    monkeypatch.setattr(chat.context_service, "plan_compaction", AsyncMock(return_value=None))
    monkeypatch.setattr(chat.db, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat.db, "last_answer_id", AsyncMock(return_value=9))
    monkeypatch.setattr(chat.db, "delete_message", deleted)
    monkeypatch.setattr(chat, "persist_turn", persisted)
    monkeypatch.setattr(chat.agent, "stream", empty)

    async def run():
        return [
            event async for event in chat.stream_reply(ChatRequest("你好", "c1", regenerate=True))
        ]

    events = asyncio.run(run())

    assert events[-1].kind == "error"
    assert not any(event.kind == "done" for event in events)
    persisted.assert_not_awaited()
    deleted.assert_not_awaited()


@pytest.mark.parametrize("mode", ["close", "cancel", "provider_error"])
def test_unfinished_reply_records_usage_without_inserting_empty_answer(monkeypatch, mode):
    async def generated(turn):
        turn.usage.update(prompt_tokens=500, completion_tokens=20)
        if mode == "cancel":
            raise asyncio.CancelledError
        if mode == "provider_error":
            raise chat.providers.ProviderError("模型回答未生成完整，请重试")
        yield ChatEvent("trace", {"probe": True})

    record = AsyncMock()
    persisted = AsyncMock()
    monkeypatch.setattr(
        chat.conversations, "ensure_conversation", AsyncMock(return_value=("c1", False))
    )
    monkeypatch.setattr(
        chat.conversations_db, "load_context_state", AsyncMock(return_value=("", 0, []))
    )
    monkeypatch.setattr(chat.context_service, "plan_compaction", AsyncMock(return_value=None))
    monkeypatch.setattr(chat.db, "load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat.db, "last_answer_id", AsyncMock(return_value=9))
    monkeypatch.setattr(chat.agent, "stream", generated)
    monkeypatch.setattr(persistence.usage_service, "record", record)
    monkeypatch.setattr(persistence, "persist_turn", persisted)

    async def run() -> None:
        events = chat.stream_reply(ChatRequest("你好", "c1", regenerate=True))
        if mode == "cancel":
            with pytest.raises(asyncio.CancelledError):
                async for _ in events:
                    pass
        else:
            async for event in events:
                if mode == "close" and event.payload.get("probe"):
                    await events.aclose()
                    break
        await asyncio.gather(*persistence._writes)

    asyncio.run(run())

    record.assert_awaited_once()
    assert record.await_args.args[0] == "c1"
    assert record.await_args.args[1]["prompt_tokens"] == 500
    persisted.assert_not_awaited()


@pytest.mark.parametrize("cancel", [False, True])
def test_chat_sse_closes_upstream_when_sending_to_client_fails(monkeypatch, cancel):
    closed = []

    async def model(*_args):
        try:
            yield "content", "开头"
        finally:
            closed.append(asyncio.current_task())

    async def service(request):
        turn = agent.Turn(
            request.message, [], Decision("chat", "测试", 1), request, Trace(), Citations()
        )
        async with aclosing(
            agent._one_round(turn, [{"role": "user", "content": "你好"}], None)
        ) as events:
            async for event in events:
                yield event

    monkeypatch.setattr(agent.providers, "stream_chat_with_tools", model)
    monkeypatch.setattr(api.service, "stream_reply", service)

    async def run() -> None:
        response = api._ChatStreamingResponse(api._events(ChatRequest("你好")))

        async def send(message):
            if message["type"] == "http.response.body":
                if cancel:
                    scope.cancel()
                    await checkpoint()
                raise OSError("客户端断开")

        with CancelScope() as scope:
            if cancel:
                await response.stream_response(send)
            else:
                with pytest.raises(OSError):
                    await response.stream_response(send)
        assert closed == [asyncio.current_task()]

    asyncio.run(run())

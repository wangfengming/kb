import asyncio
from unittest.mock import AsyncMock

from kb.chat.service import chat
from kb.chat.utils import ChatEvent, ChatRequest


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

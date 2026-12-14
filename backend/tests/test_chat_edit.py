"""编辑重发的前置校验：拒绝必须在开始流式响应之前抛出，才能变成 4xx。"""

import asyncio

import pytest

from kb.chat.service import edit
from kb.chat.utils import ChatRequest
from kb.common.errors import Rejected


def _patch_last_user(monkeypatch: pytest.MonkeyPatch, value: int | None) -> None:
    async def last_user(_conv_id: str) -> int | None:
        return value

    monkeypatch.setattr(edit.db, "last_user_message_id", last_user)


def test_edit_requires_conversation_id() -> None:
    with pytest.raises(Rejected):
        asyncio.run(edit.check_edit(ChatRequest(message="改一下", edit_message_id=1)))


def test_edit_rejects_when_target_is_not_last(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_last_user(monkeypatch, 7)
    with pytest.raises(Rejected):
        asyncio.run(
            edit.check_edit(ChatRequest(message="改一下", conversation_id="c1", edit_message_id=6))
        )


def test_edit_accepts_last_question(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_last_user(monkeypatch, 7)
    asyncio.run(
        edit.check_edit(ChatRequest(message="改一下", conversation_id="c1", edit_message_id=7))
    )


def test_edit_rejects_regenerate_combo(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_last_user(monkeypatch, 7)
    with pytest.raises(Rejected):
        asyncio.run(
            edit.check_edit(
                ChatRequest(
                    message="改一下",
                    conversation_id="c1",
                    edit_message_id=7,
                    regenerate=True,
                )
            )
        )

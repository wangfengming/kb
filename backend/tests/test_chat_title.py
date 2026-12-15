"""会话标题：起名清洗、已存在会话不重写索引，以及推送时机（done 前 / done 后补推）。"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from langchain_core.messages import AIMessage

from kb.chat.db import conversation_index
from kb.chat.db import conversations as conversations_db
from kb.chat.service import conversations
from kb.chat.service.chat import _finished_title, _late_title
from kb.chat.service.title import clean_title, generate_title
from kb.common.config import settings
from kb.providers import llm


def test_empty_title_shows_placeholder():
    """起名前的会话在列表里显示占位词，不能是空串。"""
    row = SimpleNamespace(
        id="c1", title=None, message_count=2, last_active_at=datetime(2026, 12, 11, tzinfo=UTC)
    )
    assert conversations._row_payload(row)["title"] == "新会话"


def test_clean_title_strips_label_quotes_and_trailing_punctuation():
    assert clean_title("标题：「差旅报销标准与时限」。") == "差旅报销标准与时限"


def test_clean_title_takes_first_line_and_caps_length():
    raw = "**差旅报销标准与时限**\n这是对标题的解释"
    assert clean_title(raw) == "差旅报销标准与时限"


def test_clean_title_respects_configured_length(monkeypatch):
    monkeypatch.setattr(settings, "title_max_chars", 4)
    assert clean_title("差旅报销标准与时限") == "差旅报销"


def test_generate_title_returns_none_without_model(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    assert asyncio.run(generate_title("住宿标准是多少"))[0] is None


def test_generate_title_swallows_model_errors(monkeypatch):
    class Broken:
        async def ainvoke(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("upstream down")

    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test")
    monkeypatch.setattr(llm, "chat_model", lambda *args, **kwargs: Broken())

    assert asyncio.run(generate_title("住宿标准是多少"))[0] is None


def test_generate_title_returns_model_usage(monkeypatch):
    """起名调用要带回用量，供会话累计记账。"""

    class Fake:
        async def ainvoke(self, *args: object, **kwargs: object) -> AIMessage:
            return AIMessage(
                content="差旅标准",
                usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            )

    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test")
    monkeypatch.setattr(llm, "chat_model", lambda *args, **kwargs: Fake())

    title, usage = asyncio.run(generate_title("住宿标准是多少"))

    assert title == "差旅标准"
    assert usage["prompt_tokens"] == 10
    assert usage["completion_tokens"] == 2


def test_existing_conversation_skips_index(monkeypatch):
    """已存在的会话不重建索引：标题与首条提问都不该被后来的消息改动。"""

    async def existed(conv_id: str | None) -> tuple[str, bool]:
        return str(conv_id), False

    async def should_not_index(*args: object, **kwargs: object) -> None:
        raise AssertionError("已存在的会话不该重写索引")

    monkeypatch.setattr(conversations_db, "ensure_conversation", existed)
    monkeypatch.setattr(conversation_index, "index_title", should_not_index)

    assert asyncio.run(conversations.ensure_conversation("c1", "新问题")) == ("c1", False)


def test_finished_title_reads_only_completed_tasks():
    """done 之前只读已完成的任务、不等：这一路不能被标题拖住。"""

    async def run() -> tuple[str | None, str | None]:
        ready = asyncio.create_task(asyncio.sleep(0, result="差旅报销标准"))
        pending = asyncio.create_task(asyncio.sleep(10))
        await asyncio.sleep(0.01)
        result = (_finished_title(ready), _finished_title(pending))
        pending.cancel()
        try:
            await pending
        except asyncio.CancelledError:
            pass
        return result

    assert asyncio.run(run()) == ("差旅报销标准", None)


def test_finished_title_ignores_failed_task():
    async def boom() -> str:
        raise RuntimeError("起名失败")

    async def run() -> str | None:
        task = asyncio.create_task(boom())
        await asyncio.sleep(0.01)
        return _finished_title(task)

    assert asyncio.run(run()) is None


def test_late_title_returns_when_task_finishes_in_time():
    async def run() -> str | None:
        task = asyncio.create_task(asyncio.sleep(0.01, result="差旅报销标准"))
        return await _late_title(task)

    assert asyncio.run(run()) == "差旅报销标准"


def test_late_title_gives_up_but_leaves_task_running(monkeypatch):
    """超时只放弃这次补推；任务照常落库，下次刷新能拿到。"""
    monkeypatch.setattr(settings, "title_late_wait_s", 0.01)

    async def run() -> tuple[str | None, bool]:
        task = asyncio.create_task(asyncio.sleep(10, result="太慢了"))
        result = await _late_title(task)
        alive = not task.cancelled()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return result, alive

    assert asyncio.run(run()) == (None, True)


def test_late_title_swallows_task_errors():
    async def boom() -> str:
        raise RuntimeError("起名失败")

    async def run() -> str | None:
        return await _late_title(asyncio.create_task(boom()))

    assert asyncio.run(run()) is None

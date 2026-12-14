import asyncio
import contextlib
import inspect

import langfuse
import pytest

from kb.common import observability
from kb.common.config import settings


@pytest.fixture(autouse=True)
def _reset_observability():
    observability.reset()
    yield
    observability.reset()


def _disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "langfuse_public_key", "")
    monkeypatch.setattr(settings, "langfuse_secret_key", "")


def test_disabled_without_keys(monkeypatch):
    _disable(monkeypatch)

    assert observability.enabled() is False
    assert observability.client() is None
    assert observability.langchain_config() == {}


def test_tracing_switch_wins_over_keys(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_public_key", "pk-lf")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf")
    monkeypatch.setattr(settings, "langfuse_tracing_enabled", False)

    assert observability.enabled() is False
    assert observability.client() is None


def test_trace_and_open_span_are_noops(monkeypatch):
    _disable(monkeypatch)

    async def run() -> None:
        async with observability.trace("chat.turn", session_id="c1") as span:
            assert span is None
        handle = observability.open_span("chat.turn")
        handle.update(output={"answer": "x"})
        handle.close()

    asyncio.run(run())


def test_observed_keeps_function_behaviour(monkeypatch):
    _disable(monkeypatch)

    @observability.observed("sync")
    def add(a: int, b: int) -> int:
        return a + b

    @observability.observed("async")
    async def mul(a: int, b: int) -> int:
        return a * b

    assert add(1, 2) == 3
    assert asyncio.run(mul(2, 3)) == 6


def test_observed_preserves_coroutine_identity(monkeypatch):
    """arq / FastAPI 按 iscoroutinefunction 决定是否 await，包装不能把它变成同步函数。"""
    _disable(monkeypatch)

    @observability.observed("job")
    async def job(ctx: dict, doc_id: str) -> None:
        return None

    assert inspect.iscoroutinefunction(job) is True


def test_mask_truncates_nested_strings(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_max_chars", 5)
    text = "文" * 10

    masked = observability._mask(data={"a": text, "b": [text], "n": 1})

    assert masked["a"] == "文" * 5 + "…"
    assert masked["b"] == ["文" * 5 + "…"]
    assert masked["n"] == 1


def test_mask_can_be_disabled(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_max_chars", 0)
    text = "文" * 10

    assert observability._truncate(text, 0) == text


def test_mask_redacts_common_pii(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_max_chars", 0)
    text = (
        "电话 13800138000，身份证 110101199001011234，邮箱 user@example.com，IP 10.0.0.1，金额 800"
    )

    masked = observability._mask(data={"text": text, "nested": [text]})

    assert "13800138000" not in masked["text"]
    assert "110101199001011234" not in masked["text"]
    assert "user@example.com" not in masked["text"]
    assert "10.0.0.1" not in masked["text"]
    assert "800" in masked["text"]
    assert "[手机号]" in masked["nested"][0]


def test_mask_redacts_bank_card(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_max_chars", 0)

    masked = observability._mask(data="卡号 6222021234567890123")

    assert "6222021234567890123" not in masked
    assert "[银行卡]" in masked


def test_trace_yields_real_span_and_closes(monkeypatch):
    """钉住 ExitStack 不能直接当 span 用：根 span 必须支持 update。"""

    class _FakeSpan:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        def update(self, **fields) -> None:
            self.updates.append(fields)

    class _FakeClient:
        def __init__(self) -> None:
            self.spans: list[_FakeSpan] = []

        def start_as_current_observation(self, **kwargs):
            span = _FakeSpan()
            self.spans.append(span)
            return contextlib.nullcontext(span)

    fake = _FakeClient()
    monkeypatch.setattr(observability, "_client", fake)
    monkeypatch.setattr(observability, "_client_ready", True)
    monkeypatch.setattr(langfuse, "propagate_attributes", lambda **kwargs: contextlib.nullcontext())

    async def run() -> None:
        async with observability.trace("chat.turn", session_id="c1") as span:
            span.update(input={"message": "q"})
        handle = observability.open_span("tool")
        handle.update(output={"ok": True})
        handle.close()

    asyncio.run(run())

    assert fake.spans[0].updates == [{"input": {"message": "q"}}]
    assert fake.spans[1].updates == [{"output": {"ok": True}}]


def test_mark_error_is_noop_when_disabled(monkeypatch):
    _disable(monkeypatch)

    observability.mark_error("boom")


def test_mark_error_marks_current_span(monkeypatch):
    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def update_current_span(self, **fields) -> None:
            self.calls.append(fields)

    fake = _FakeClient()
    monkeypatch.setattr(observability, "_client", fake)

    observability.mark_error("工具执行失败")

    assert fake.calls == [{"level": "ERROR", "status_message": "工具执行失败"}]


def test_set_input_is_noop_when_disabled(monkeypatch):
    _disable(monkeypatch)

    observability.set_input({"query": "q"})


def test_set_input_writes_current_span(monkeypatch):
    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def update_current_span(self, **fields) -> None:
            self.calls.append(fields)

    fake = _FakeClient()
    monkeypatch.setattr(observability, "_client", fake)

    observability.set_input({"query": "制度"})

    assert fake.calls == [{"input": {"query": "制度"}}]


def test_shutdown_stops_client_recreation(monkeypatch):
    """退出阶段仍可能有后台任务调用 client()，不能让它们重建客户端。"""

    class _FakeClient:
        def flush(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

    monkeypatch.setattr(observability, "_client", _FakeClient())
    monkeypatch.setattr(observability, "_client_ready", True)
    monkeypatch.setattr(settings, "langfuse_public_key", "pk-lf")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf")

    asyncio.run(observability.shutdown())

    assert observability.client() is None


def test_span_metadata_carries_route():
    from kb.chat.service import chat as service

    metadata = service._span_metadata(service.ChatRequest(message="q"), "kb")

    assert metadata == {"regenerate": False, "edit": False, "route": "kb"}

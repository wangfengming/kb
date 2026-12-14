"""外部调用重试语义：429/5xx 重试，4xx 直接失败，避免把配置错误重跑三遍。"""

import asyncio

import pytest

from kb import providers
from kb.common.errors import ProviderError


class _Response:
    def __init__(self, status: int, payload: dict | None = None, text: str = "", headers=None):
        self.status_code = status
        self._payload = payload or {}
        self.text = text
        self.headers = headers or {}

    def json(self) -> dict:
        return self._payload


class _Client:
    def __init__(self, responses: list[_Response]) -> None:
        self.responses = responses
        self.calls = 0

    async def post(self, *args, **kwargs) -> _Response:
        self.calls += 1
        assert self.calls <= len(self.responses), "请求次数超出用例预设"
        return self.responses[self.calls - 1]


def test_post_json_retries_429(monkeypatch):
    monkeypatch.setattr(providers, "RETRY_BASE_DELAY_S", 0)
    client = _Client([_Response(429, headers={"retry-after": "0"}), _Response(200, {"ok": 1})])
    monkeypatch.setattr(providers, "client", lambda: client)

    data = asyncio.run(providers._post_json("http://x", {}, {}, "embedding"))

    assert data == {"ok": 1}
    assert client.calls == 2


def test_post_json_retries_5xx_then_succeeds(monkeypatch):
    monkeypatch.setattr(providers, "RETRY_BASE_DELAY_S", 0)
    client = _Client([_Response(503), _Response(502), _Response(200, {"ok": 1})])
    monkeypatch.setattr(providers, "client", lambda: client)

    assert asyncio.run(providers._post_json("http://x", {}, {}, "embedding")) == {"ok": 1}
    assert client.calls == 3


def test_post_json_does_not_retry_4xx(monkeypatch):
    monkeypatch.setattr(providers, "RETRY_BASE_DELAY_S", 0)
    client = _Client([_Response(400, text="bad key")])
    monkeypatch.setattr(providers, "client", lambda: client)

    with pytest.raises(ProviderError) as caught:
        asyncio.run(providers._post_json("http://x", {}, {}, "embedding"))

    assert caught.value.retryable is False
    assert client.calls == 1


def test_post_json_gives_up_after_three_attempts(monkeypatch):
    monkeypatch.setattr(providers, "RETRY_BASE_DELAY_S", 0)
    client = _Client([_Response(503), _Response(503), _Response(503)])
    monkeypatch.setattr(providers, "client", lambda: client)

    with pytest.raises(ProviderError) as caught:
        asyncio.run(providers._post_json("http://x", {}, {}, "embedding"))

    assert caught.value.retryable is True
    assert client.calls == 3

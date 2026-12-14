import asyncio

import pytest

from kb import providers
from kb.common.config import settings
from kb.providers import embedding


@pytest.fixture(autouse=True)
def _clear_embed_cache():
    providers.reset_embed_cache()
    yield
    providers.reset_embed_cache()


def test_embed_query_reuses_cached_vector(monkeypatch):
    calls: list[tuple[list[str], str]] = []

    async def fake(texts: list[str], text_type: str) -> list[list[float]]:
        calls.append((list(texts), text_type))
        return [[1.0, 0.0]]

    monkeypatch.setattr(embedding, "embed", fake)

    first = asyncio.run(providers.embed_query(" 制度 "))
    second = asyncio.run(providers.embed_query("制度"))

    assert first == second == [1.0, 0.0]
    assert calls == [(["制度"], "query")]


def test_embed_query_coalesces_concurrent_misses(monkeypatch):
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(texts: list[str], text_type: str) -> list[list[float]]:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return [[2.0]]

    monkeypatch.setattr(embedding, "embed", slow)

    async def scenario():
        tasks = [asyncio.create_task(providers.embed_query("q")) for _ in range(3)]
        await started.wait()
        await asyncio.sleep(0.01)  # 让其余等待者挂到同一个在途任务
        release.set()
        return await asyncio.gather(*tasks)

    assert asyncio.run(scenario()) == [[2.0], [2.0], [2.0]]
    assert calls == 1


def test_embed_query_does_not_cache_failure(monkeypatch):
    attempts = 0

    async def flaky(texts: list[str], text_type: str) -> list[list[float]]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("boom")
        return [[3.0]]

    monkeypatch.setattr(embedding, "embed", flaky)

    with pytest.raises(RuntimeError):
        asyncio.run(providers.embed_query("q"))
    assert asyncio.run(providers.embed_query("q")) == [3.0]
    assert attempts == 2


def test_cancelling_one_waiter_keeps_shared_request(monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(texts: list[str], text_type: str) -> list[list[float]]:
        started.set()
        await release.wait()
        return [[4.0]]

    monkeypatch.setattr(embedding, "embed", slow)

    async def scenario():
        first = asyncio.create_task(providers.embed_query("q"))
        await started.wait()
        second = asyncio.create_task(providers.embed_query("q"))
        await asyncio.sleep(0.01)
        first.cancel()
        release.set()
        result = await second
        with pytest.raises(asyncio.CancelledError):
            await first
        return result

    assert asyncio.run(scenario()) == [4.0]


def test_embed_query_returns_a_copy(monkeypatch):
    """调用方改返回值不能污染缓存里的共享向量。"""

    async def fake(texts: list[str], text_type: str) -> list[list[float]]:
        return [[1.0, 2.0]]

    monkeypatch.setattr(embedding, "embed", fake)

    first = asyncio.run(providers.embed_query("q"))
    first[0] = 99.0
    second = asyncio.run(providers.embed_query("q"))

    assert second == [1.0, 2.0]


def test_embed_cache_can_be_disabled(monkeypatch):
    monkeypatch.setattr(settings, "embed_cache_ttl_s", 0)
    calls = 0

    async def fake(texts: list[str], text_type: str) -> list[list[float]]:
        nonlocal calls
        calls += 1
        return [[5.0]]

    monkeypatch.setattr(embedding, "embed", fake)

    asyncio.run(providers.embed_query("q"))
    asyncio.run(providers.embed_query("q"))

    assert calls == 2


def test_query_key_changes_with_embedding_model(monkeypatch):
    before = embedding._query_key("q")
    monkeypatch.setattr(settings, "embedding_model", "another-model")

    assert embedding._query_key("q") != before

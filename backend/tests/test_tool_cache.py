import asyncio

import pytest

from kb.chat.generation import tools
from kb.chat.generation.evidence import Citations
from kb.common.cache import TTLCache
from kb.common.errors import ProviderError


@pytest.fixture(autouse=True)
def _clear_tool_cache():
    tools.reset_cache()
    yield
    tools.reset_cache()


def test_ttl_cache_expires_by_clock():
    now = [0.0]
    cache = TTLCache[str](ttl_s=10, max_items=8, clock=lambda: now[0])

    cache.set("a", "1")
    assert cache.get("a") == "1"

    now[0] = 10.0
    assert cache.get("a") is None


def test_ttl_cache_evicts_least_recently_used():
    cache = TTLCache[str](ttl_s=60, max_items=2)

    cache.set("a", "1")
    cache.set("b", "2")
    assert cache.get("a") == "1"  # 访问让 a 变成最近使用
    cache.set("c", "3")

    assert cache.get("b") is None
    assert cache.get("a") == "1"
    assert cache.get("c") == "3"


def test_ttl_cache_can_be_disabled():
    cache = TTLCache[str](ttl_s=0, max_items=8)

    cache.set("a", "1")
    assert cache.get("a") is None


def test_web_search_reuses_cached_results(monkeypatch):
    calls: list[tuple[str, int]] = []

    async def fake(query: str, count: int = 5) -> list[dict]:
        calls.append((query, count))
        return [{"title": "标题", "url": "https://example.com/a", "snippet": "摘要"}]

    monkeypatch.setattr(tools.providers, "web_search", fake)
    tool = tools.build(Citations(), None)["web_search"]

    first = asyncio.run(tools.run(tool, '{"query": "制度", "count": 3}', "c1"))
    second = asyncio.run(tools.run(tool, '{"query": "制度", "count": 3}', "c2"))

    assert calls == [("制度", 3)]
    assert first.text == second.text


def test_web_search_does_not_cache_failure(monkeypatch):
    calls: list[str] = []

    async def flaky(query: str, count: int = 5) -> list[dict]:
        calls.append(query)
        if len(calls) == 1:
            raise ProviderError("搜索服务 500")
        return [{"title": "标题", "url": "https://example.com/a", "snippet": "摘要"}]

    monkeypatch.setattr(tools.providers, "web_search", flaky)
    tool = tools.build(Citations(), None)["web_search"]

    failed = asyncio.run(tools.run(tool, '{"query": "制度"}', "c1"))
    retried = asyncio.run(tools.run(tool, '{"query": "制度"}', "c2"))

    assert failed.text.startswith("工具执行失败")
    assert "标题" in retried.text
    assert calls == ["制度", "制度"]


def test_web_search_coalesces_concurrent_misses(monkeypatch):
    calls = 0
    gate = asyncio.Event()

    async def slow(query: str, count: int = 5) -> list[dict]:
        nonlocal calls
        calls += 1
        await gate.wait()
        return [{"title": "标题", "url": "https://example.com/a", "snippet": "摘要"}]

    monkeypatch.setattr(tools.providers, "web_search", slow)
    tool = tools.build(Citations(), None)["web_search"]

    async def scenario():
        first = asyncio.create_task(tools.run(tool, '{"query": "制度"}', "c1"))
        second = asyncio.create_task(tools.run(tool, '{"query": "制度"}', "c2"))
        await asyncio.sleep(0.01)  # 两边都已进入未命中，等同一个请求
        gate.set()
        return await asyncio.gather(first, second)

    first, second = asyncio.run(scenario())

    assert calls == 1
    assert first.text == second.text
    assert tools._search_flight.inflight == 0


def test_read_url_reuses_cached_page_and_single_citation(monkeypatch):
    calls: list[str] = []

    async def fake_fetch(url: str) -> tuple[str, str]:
        calls.append(url)
        return "页面标题", "正文"

    monkeypatch.setattr(tools.urltool, "fetch_page", fake_fetch)
    citations = Citations()
    tool = tools.build(citations, None)["read_url"]

    first = asyncio.run(tools.run(tool, '{"url": "https://example.com/a"}', "c1"))
    second = asyncio.run(tools.run(tool, '{"url": "https://example.com/a"}', "c2"))

    assert calls == ["https://example.com/a"]
    assert first.text == second.text
    assert len(citations.items) == 1

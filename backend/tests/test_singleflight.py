import asyncio

from kb.common.cache import TTLCache
from kb.common.singleflight import SingleFlight


def test_clear_prevents_inflight_task_from_repopulating_cache():
    """clear 之后旧请求仍返回给等待者，但不能把结果写回新缓存。"""
    cache = TTLCache[int](ttl_s=60, max_items=8)
    flight = SingleFlight(cache)
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def scenario():
        async def fetch() -> int:
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await release.wait()
            return calls

        first = asyncio.create_task(flight.run("k", fetch, label="测试"))
        await started.wait()
        flight.clear()
        release.set()

        assert await first == 1
        assert cache.get("k") is None

        assert await flight.run("k", fetch, label="测试") == 2
        assert cache.get("k") == 2
        assert flight.inflight == 0

    asyncio.run(scenario())

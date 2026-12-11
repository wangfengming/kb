"""进程内 single-flight：同 key 并发未命中只发一次请求，成功后写 TTL 缓存。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from kb.common.cache import TTLCache

log = logging.getLogger(__name__)


class SingleFlight[T]:
    """把同 key 的并发未命中合并成一次请求；取消单个等待者不影响共享任务。"""

    def __init__(self, cache: TTLCache[T]) -> None:
        self._cache = cache
        self._inflight: dict[str, asyncio.Task[T]] = {}
        # clear 之后旧任务仍可能完成；用代次拦住它们的回写
        self._generation = 0

    @property
    def inflight(self) -> int:
        """当前在途请求数；测试与排查用。"""
        return len(self._inflight)

    async def run(
        self,
        key: str,
        fetch: Callable[[], Awaitable[T]],
        *,
        label: str,
    ) -> T:
        """先查缓存，再合并在途请求，最后才真正调用 `fetch`；失败不写缓存。"""
        cached = self._cache.get(key)
        if cached is not None:
            log.info("%s命中缓存：%s", label, _log_key(key))
            return cached
        task = self._inflight.get(key)
        if task is not None:
            log.info("%s合并同键并发请求：%s", label, _log_key(key))
            return await asyncio.shield(task)
        task = asyncio.create_task(self._fetch_and_store(key, fetch, self._generation))
        self._inflight[key] = task
        task.add_done_callback(lambda done: self._finish(key, done))
        return await asyncio.shield(task)

    def clear(self) -> None:
        """清空缓存与在途表；已发出的请求完成后不再写回缓存。"""
        self._generation += 1
        self._cache.clear()
        self._inflight.clear()

    async def _fetch_and_store(
        self, key: str, fetch: Callable[[], Awaitable[T]], generation: int
    ) -> T:
        value = await fetch()
        # 期间发生过 clear：结果仍返回给等待者，但不再污染新缓存
        if generation == self._generation:
            self._cache.set(key, value)
        return value

    def _finish(self, key: str, task: asyncio.Task[T]) -> None:
        # 只清理自己那条：clear 之后同 key 可能已有新的在途任务
        if self._inflight.get(key) is task:
            del self._inflight[key]
        if not task.cancelled():
            # 所有等待者都已断开时没人取异常，这里读一次避免 "never retrieved" 告警
            task.exception()


def _log_key(key: str) -> str:
    """缓存键可能含 NUL 或很长；日志里换成可读、可截断的形式。"""
    return key.replace("\x00", " · ")[:120]

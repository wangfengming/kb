"""进程内 TTL 缓存。

只服务单进程、单次运行：重启即失效，正好匹配联网工具结果的时效性，
也就不需要为此引入 Redis 或落盘。
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable


class TTLCache[T]:
    """按条目数上限淘汰、按 TTL 过期的进程内缓存。

    ttl_s <= 0 表示停用：get 恒为 None、set 不写入，便于临时关掉缓存排查。
    超过 max_items 时淘汰最久未用的条目，避免大网页把内存撑大。
    """

    def __init__(
        self,
        ttl_s: float,
        max_items: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s = ttl_s
        self._max_items = max_items
        self._clock = clock
        self._items: OrderedDict[str, tuple[float, T]] = OrderedDict()

    def get(self, key: str) -> T | None:
        """未命中或已过期时返回 None；判空要靠外层保证值本身不是 None。"""
        if self._ttl_s <= 0:
            return None
        hit = self._items.get(key)
        if hit is None:
            return None
        expires_at, value = hit
        if expires_at <= self._clock():
            del self._items[key]
            return None
        self._items.move_to_end(key)
        return value

    def set(self, key: str, value: T) -> None:
        if self._ttl_s <= 0:
            return
        self._items[key] = (self._clock() + self._ttl_s, value)
        self._items.move_to_end(key)
        while len(self._items) > self._max_items:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()

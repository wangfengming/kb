"""进程退出时的资源释放：逐项兜异常，一个客户端关不掉不能挡住其余释放。"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence

log = logging.getLogger(__name__)


async def release_all(steps: Sequence[tuple[str, Callable[[], Awaitable[None]]]]) -> None:
    """按给定顺序执行释放步骤，任一项失败只记日志。

    取消异常不属于失败：它照常向上传播，避免退出阶段吞掉停机信号。
    """
    for name, closer in steps:
        try:
            await closer()
        except Exception:  # 记录后继续下一项；失败原因和堆栈都要留下
            log.warning("%s 关闭失败", name, exc_info=True)

"""压缩编排：先推一条 running 轨迹，再执行一次压到低水位。

放在 service 层是因为它要推 SSE 事件；`generation/context` 只负责取数与摘要本身。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

from kb.chat.generation import context as context_service
from kb.chat.utils import ChatEvent, Trace, elapsed_ms


@dataclass
class CompactedTurn:
    """压缩结果：调用方按引用读回新的摘要与水位，不需要压缩时原样带回。"""

    summary: str
    upto: int


async def stream_compaction(
    holder: CompactedTurn,
    conv_id: str,
    memory_text: str,
    trace: Trace,
    *,
    before_id: int | None = None,
) -> AsyncIterator[ChatEvent]:
    """需要压缩时先推 running 轨迹再压；不需要压缩时什么都不发。

    压缩从高水位一次压到低水位，可能要几十秒：不给反馈界面看起来像卡死。
    """
    plan = await context_service.plan_compaction(
        conv_id, holder.summary, holder.upto, memory_text, before_id=before_id
    )
    if plan is None:
        return
    step = trace.add(
        "tool",
        "压缩上下文",
        context_service.running_detail(plan),
        running=True,
        name="compact_history",
    )
    yield ChatEvent("trace", trace.payload())
    started = time.perf_counter()
    holder.summary, holder.upto = await context_service.run_compaction(plan, holder.summary)
    step.detail = context_service.result_detail(plan, holder.summary)
    step.finish(elapsed_ms(started))

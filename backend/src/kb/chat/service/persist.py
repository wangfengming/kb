"""一轮回答的落库：正常结束与用户停止共用同一条写入路径。"""

from __future__ import annotations

import asyncio
import logging

from kb.chat.db import continuation as continuation_db
from kb.chat.db import messages as db
from kb.chat.generation import agent
from kb.chat.generation.evidence import Citations
from kb.chat.service import usage as usage_service
from kb.chat.utils import Decision, Trace, elapsed_ms

log = logging.getLogger(__name__)

# 停止时补写的后台任务：不留引用的话，任务对象可能被 GC 提前回收
_writes: set[asyncio.Task] = set()


async def persist_turn(
    conv_id: str,
    decision: Decision,
    citations: Citations,
    content: str,
    trace: Trace,
    started: float,
    timings: dict[str, int],
    usage: dict,
    stopped: bool = False,
) -> None:
    """写助手消息；把真实墙钟、阶段耗时和本轮模型用量一并落库。"""
    # running 是流式期间的临时状态；停止生成时可能有步骤没收尾，落库前统一清掉
    trace.settle()
    await db.add_assistant_message(
        conv_id,
        content,
        decision.intent,
        {
            "confidence": decision.confidence,
            "reason": decision.reason,
            "sources": citations.payload(),
            "trace": trace.payload(),
            "latency_ms": {
                "total_ms": elapsed_ms(started),
                "intent_ms": timings.get("intent_ms", 0),
                "intent_tokens": timings.get("intent_tokens", 0),
                "intent_cache_hit": timings.get("intent_cache_hit", 0),
                "retrieval_ms": timings.get("retrieval_ms", 0),
                "memory_ms": timings.get("memory_ms", 0),
                "llm_ms": timings.get("llm_ms", 0),
            },
        },
        usage,
        stopped=stopped,
    )


def persist_stopped(
    conv_id: str,
    decision: Decision,
    citations: Citations,
    turn: agent.Turn,
    trace: Trace,
    started: float,
    timings: dict[str, int],
    intent_usage: dict,
) -> None:
    """把停止前的半截回答补写成 stopped 消息。

    取消是级别触发的：调用方在取消域里不能 await，这里改成独立任务写库；
    一个字都没流出去就不写，留提问让用户重试。
    """
    content = "".join(turn.reply.parts)
    if not content:
        return
    usage = usage_service.merge_usage(intent_usage, turn.usage)
    task = asyncio.create_task(
        persist_turn(
            conv_id, decision, citations, content, trace, started, timings, usage, stopped=True
        )
    )
    _writes.add(task)
    task.add_done_callback(_write_done)


def persist_continuation(
    message_id: int,
    delta: str,
    turn: agent.Turn,
    started: float,
) -> None:
    """续写被中断：把已经流出的增量交给独立任务追加，保留 stopped 以便再次继续。

    取消域里不能 await；一个字都没续出来就不写。
    """
    if not delta.strip():
        return
    turn.trace.settle()
    task = asyncio.create_task(
        continuation_db.append_answer(
            message_id,
            delta,
            usage=turn.usage,
            elapsed_ms=elapsed_ms(started),
            trace=turn.trace.payload(),
            finished=False,
        )
    )
    _writes.add(task)
    task.add_done_callback(_write_done)


def _write_done(task: asyncio.Task) -> None:
    _writes.discard(task)
    if not task.cancelled() and (error := task.exception()) is not None:
        log.warning("半截内容落库失败：%s", error)

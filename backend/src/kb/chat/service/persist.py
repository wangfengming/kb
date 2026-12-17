"""一轮回答的落库：正常结束与用户停止共用同一条写入路径。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from kb.chat.db import continuation as continuation_db
from kb.chat.db import messages as db
from kb.chat.generation import agent
from kb.chat.generation.evidence import Citations
from kb.chat.service import usage as usage_service
from kb.chat.utils import Decision, Trace, elapsed_ms

log = logging.getLogger(__name__)

# 停止时补写的后台任务：不留引用的话，任务对象可能被 GC 提前回收
_writes: set[asyncio.Task] = set()


async def set_rewritten(message_id: int | None, question: str) -> None:
    """补记独立问题；调试字段写失败不影响回答。"""
    if message_id is None:
        return
    try:
        await db.set_rewritten_query(message_id, question)
    except Exception as exc:  # noqa: BLE001 - 调试字段，不能阻断主流程
        log.warning("独立问题落库失败：%s", exc)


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
    turn: agent.Turn,
    started: float,
    timings: dict[str, int],
    intent_usage: dict,
) -> None:
    """把停止前的半截回答补写成 stopped 消息。

    取消是级别触发的：调用方在取消域里不能 await，这里改成独立任务写库；
    无正文时只记已知用量，留提问让用户重试。
    """
    content = "".join(turn.reply.parts)
    usage = usage_service.merge_usage(intent_usage, turn.usage)
    if not content.strip():
        persist_usage(turn.conv_id, usage)
        return
    _schedule_write(
        persist_turn(
            turn.conv_id,
            turn.decision,
            turn.citations,
            content,
            turn.trace,
            started,
            timings,
            usage,
            stopped=True,
        )
    )


def persist_usage(conv_id: str, usage: dict) -> None:
    """没有助手消息可落库时，仍把供应商已报告的用量计入会话。"""
    if usage.get("prompt_tokens") or usage.get("completion_tokens"):
        _schedule_write(usage_service.record(conv_id, usage))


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
        persist_usage(turn.conv_id, turn.usage)
        return
    turn.trace.settle()
    _schedule_write(_append_stopped(message_id, delta, turn, elapsed_ms(started)))


async def _append_stopped(message_id: int, delta: str, turn: agent.Turn, elapsed: int) -> None:
    written = await continuation_db.append_answer(
        message_id,
        delta,
        usage=turn.usage,
        elapsed_ms=elapsed,
        trace=turn.trace.payload(),
        finished=False,
    )
    if not written:
        await usage_service.record(turn.conv_id, turn.usage)


def _schedule_write(write: Coroutine[Any, Any, object]) -> None:
    task = asyncio.create_task(write)
    _writes.add(task)
    task.add_done_callback(_write_done)


def _write_done(task: asyncio.Task) -> None:
    _writes.discard(task)
    if not task.cancelled() and (error := task.exception()) is not None:
        log.warning("未完成轮次写入失败：%s", error)

"""续写被停止的回答：不重跑意图与检索，只把缺的那一段生成完。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing

from kb import providers
from kb.chat.db import continuation as continuation_db
from kb.chat.db import conversations as conversations_db
from kb.chat.db import messages as db
from kb.chat.generation import agent, citation_check
from kb.chat.generation import context as context_service
from kb.chat.generation.evidence import Citations
from kb.chat.service import usage as usage_service
from kb.chat.service.persist import persist_continuation, persist_usage
from kb.chat.utils import ChatEvent, ChatRequest, Decision, Trace, elapsed_ms, meta_payload
from kb.common import observability

log = logging.getLogger(__name__)


async def stream(request: ChatRequest) -> AsyncGenerator[ChatEvent]:
    """续写被停止的回答：不重跑意图与检索，只把缺的那一段生成完。"""
    conv_id = request.conversation_id
    assert conv_id is not None
    yield ChatEvent("session", {"conversation_id": conv_id})
    answer = await continuation_db.load_continuable_answer(
        conv_id, int(request.continue_message_id or 0)
    )
    if answer is None:
        yield ChatEvent("error", {"message": "这条回答不能继续：它已经不是最后一条，或已被继续过"})
        return

    started = time.perf_counter()
    summary, summary_upto, _memory_ids = await conversations_db.load_context_state(conv_id)
    history = await db.load_history(
        conv_id, after_id=summary_upto, before_id=int(answer["question_id"])
    )
    # span 在读取之后再开：读取抛错时不会有没关掉的 span
    span = observability.open_span(
        "chat.continue",
        session_id=conv_id,
        tags=["chat", "continue"],
        trace_name="续写回答",
        metadata={"message_id": answer["message_id"]},
        input={"question": answer["question"]},
    )
    citations = Citations(answer["sources"])
    decision = Decision(str(answer["route"]), "继续上一条回答", 1.0)
    turn = agent.Turn(
        question=str(answer["question"]),
        history=history,
        decision=decision,
        request=request,
        trace=_trace_from(answer["trace"]),
        citations=citations,
        allow_tools=False,
        history_tokens=context_service.history_token_budget(summary),
        conversation_summary=summary,
        conv_id=conv_id,
    )
    # 进入落库之后不再补写「已停止」：取消恰好落在写入中间时，宁可少一条也不能写重
    settled = False
    try:
        yield ChatEvent("meta", meta_payload(decision, citations))
        async with aclosing(agent.stream_continuation(turn, str(answer["content"]))) as events:
            async for event in events:
                yield event
        delta = "".join(turn.reply.parts)
        if not delta.strip():
            persist_usage(conv_id, turn.usage)
            yield ChatEvent("error", {"message": "没有生成新内容，请重试"})
            return
        content = str(answer["content"]) + delta
        turn.trace.add("thinking", "续写回答", None, turn.llm_ms)
        citation_check.note(turn.trace, content, len(citations.items))
        turn.trace.settle()
        merged_trace = turn.trace.payload()
        settled = True
        written = await continuation_db.append_answer(
            int(answer["message_id"]),
            delta,
            usage=turn.usage,
            elapsed_ms=elapsed_ms(started),
            trace=merged_trace,
            finished=True,
        )
        if not written:
            persist_usage(conv_id, turn.usage)
            yield ChatEvent("error", {"message": "这条回答已经被继续过，请刷新后查看"})
            return
        span.update(output={"answer": content[:2000]})
        # 工具没重跑，引用还是原来那份；再推一次 meta 让前端引用面板保持完整
        yield ChatEvent("meta", meta_payload(decision, citations))
        yield ChatEvent("trace", merged_trace)
        try:
            snapshot = await usage_service.snapshot(conv_id)
            if snapshot is not None:
                yield ChatEvent("usage", snapshot)
        except Exception as exc:  # noqa: BLE001 - 记账失败不影响本轮回答
            log.warning("会话用量读取失败：%s", exc)
        yield ChatEvent(
            "done",
            {
                "conversation_id": conv_id,
                "content": content,
                "message_id": int(answer["message_id"]),
            },
        )
    except providers.ProviderError as exc:
        if not settled:
            persist_usage(conv_id, turn.usage)
        span.update(level="ERROR", status_message=str(exc))
        yield ChatEvent("error", {"message": str(exc)})
    except (asyncio.CancelledError, GeneratorExit):
        # 客户端断开：已经续出来的那段不能白丢，写库交给独立任务，stopped 保持 true
        if not settled:
            persist_continuation(
                int(answer["message_id"]),
                "".join(turn.reply.parts),
                turn,
                started,
            )
        raise
    finally:
        span.close()


def _trace_from(payload: object) -> Trace:
    """把落库的轨迹还原成可继续追加的 Trace；形状不对就当空轨迹。"""
    trace = Trace()
    steps = payload.get("steps") if isinstance(payload, dict) else None
    if not isinstance(steps, list):
        return trace
    for raw in steps:
        if not isinstance(raw, dict):
            continue
        # 不还原 running：历史里即使残留 true（停止时正在跑工具），续写时也不是执行中
        trace.add(
            str(raw.get("kind") or "thinking"),
            str(raw.get("title") or ""),
            raw.get("detail") if isinstance(raw.get("detail"), str) else None,
            raw.get("duration_ms") if isinstance(raw.get("duration_ms"), int) else None,
        )
    return trace

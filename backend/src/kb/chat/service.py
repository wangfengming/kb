"""对话编排：改写 → 意图 → agent 执行 → 落库。

这里不是固定流水线：意图只决定「给模型哪些工具」，真正的检索/联网由模型自己决定调用，
每一步都写进 trace 给前端折叠展示。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from kb.chat import agent, db
from kb.chat.tools import Citations
from kb.chat.utils import (
    GREETING,
    INTENT_PROMPT,
    REWRITE_PROMPT,
    ChatEvent,
    ChatRequest,
    Decision,
    Trace,
    elapsed_ms,
    format_history,
    is_followup,
    web_allowed,
)
from kb.common.config import settings
from kb.common.service import providers, urltool
from kb.memory import service as memory_service
from kb.memory.service import Memory
from kb.memory.utils import render_identity, should_extract
from kb.memory.utils import summary as memory_summary

log = logging.getLogger(__name__)
MAX_REWRITE_CHARS = 200

# 后台记忆抽取任务：不留引用的话，任务对象可能被 GC 提前回收
_background: set[asyncio.Task] = set()


async def stream_reply(
    request: ChatRequest,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[ChatEvent]:
    """产出 session → trace → meta → token… → done；断开时不再写库。"""
    conv_id = await db.ensure_conversation(request.conversation_id, request.message)
    yield ChatEvent("session", {"conversation_id": conv_id})

    trace = Trace()
    citations = Citations()
    history = await db.load_history(conv_id)

    # 先把这一步推给前端：意图分类要 1–3 秒，界面必须立刻能看到"思考中"
    needs_rewrite = bool(history) and is_followup(request.message)
    rewrite_step = (
        trace.add("thinking", "改写追问", "检查是否需要补全指代…") if needs_rewrite else None
    )
    intent_step = trace.add("thinking", "判断意图", "正在识别问题类型…")
    yield ChatEvent("trace", trace.payload())

    identity: list[Memory] = []
    if rewrite_step:
        try:
            identity = await memory_service.identity()
        except Exception as exc:  # noqa: BLE001 - 记忆是增强项，读不到也要能改写
            log.warning("长期记忆身份读取失败：%s", exc)
    question, rewritten = await _standalone_question(
        history, request.message, rewrite_step, identity
    )
    if not request.regenerate:
        await db.add_user_message(conv_id, request.message, rewritten)
    # 重新生成会覆盖上一条回答；只有本次生成成功时才丢弃旧的
    superseded = await db.last_assistant_id(conv_id) if request.regenerate else None

    try:
        decision = await _intent(question, request, intent_step)
        memories = await _recall_memories(question, trace)
        yield ChatEvent("trace", trace.payload())
        yield ChatEvent("meta", _meta_payload(decision, citations))

        turn = agent.Turn(
            question=question,
            history=history,
            decision=decision,
            request=request,
            trace=trace,
            citations=citations,
            memories=memories,
        )
        async for event in agent.stream(turn, is_disconnected):
            yield event
        if turn.reply.stopped:
            return

        # 工具结果在生成过程中才确定，收尾时再补一次 meta，前端引用面板才是全的
        yield ChatEvent("meta", _meta_payload(decision, citations))
        content = "".join(turn.reply.parts)
        await _persist(conv_id, decision, citations, content, trace)
        if superseded is not None:
            await db.delete_message(superseded)
        _schedule_remember(conv_id, request.message, content)
        yield ChatEvent("trace", trace.payload())
        yield ChatEvent("done", {"conversation_id": conv_id, "content": content})
    except providers.ProviderError as exc:
        yield ChatEvent("error", {"message": str(exc)})


# ---------------------------------------------------------------- 意图


async def _intent(question: str, request: ChatRequest, step) -> Decision:
    """规则命中就不花模型调用；否则让分类器在 chat / kb / web 里选一个。

    结果写回调用方预先建好的步骤，界面上这一行从"正在识别"原地变成结论。
    """
    started = time.perf_counter()
    rule = _rule_intent(question, request.web_mode)
    if rule is not None:
        step.detail = f"{rule.reason}，直接路由到 {rule.intent}"
        step.duration_ms = elapsed_ms(started)
        return rule

    intent, confidence, reason = await _classify(question)
    step.duration_ms = elapsed_ms(started)
    if intent == "web" and not web_allowed(request.web_mode):
        step.detail = f"判为 web（{confidence:.2f}）：{reason}；但联网未开启，改为检索知识库"
        return Decision("kb", "联网未开启，回退知识库", confidence)
    step.detail = f"判为 {intent}（置信度 {confidence:.2f}）：{reason}"
    return Decision(intent, reason, confidence)


def _rule_intent(message: str, web_mode: str) -> Decision | None:
    if GREETING.match(message):
        return Decision("chat", "寒暄/致谢", 1.0)
    if urltool.extract_url(message):
        return Decision("web", "消息里给了链接", 1.0)
    if web_mode != "force":
        return None
    if web_allowed(web_mode):
        return Decision("web", "用户要求强制联网", 1.0)
    return Decision("chat", "未开启联网能力", 1.0)


async def _classify(message: str) -> tuple[str, float, str]:
    """分类失败按 kb 处理：宁可明确拒答，也不擅自编答案。"""
    try:
        data = await providers.complete_json(
            INTENT_PROMPT.format(question=message), settings.llm_classifier_model
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("意图分类不可用：%s", exc)
        data = {}

    intent = str(data.get("intent") or "").lower()
    if intent not in {"chat", "kb", "web"}:
        intent = "kb"
    try:
        confidence = float(data.get("confidence") or 0.5)
    except (TypeError, ValueError):
        confidence = 0.5
    return intent, confidence, str(data.get("reason") or "规则兜底")


async def _recall_memories(question: str, trace: Trace) -> list[Memory]:
    """召回长期记忆；失败只降级这一层，不阻断回答。"""
    if not settings.memory_enabled:
        return []
    started = time.perf_counter()
    try:
        items = await memory_service.recall(question)
        detail = memory_summary(items)
    except Exception as exc:  # noqa: BLE001 - 记忆是增强项，任何失败都不能影响回答
        log.warning("长期记忆召回失败：%s", exc)
        items, detail = [], f"召回失败，本轮不使用记忆：{exc}"
    trace.add("thinking", "回忆长期记忆", detail, elapsed_ms(started))
    return items


def _schedule_remember(conv_id: str, message: str, answer: str) -> None:
    """抽取放在回答完成后后台跑：记忆是增强项，不能拖住 SSE 的 done。"""
    if not settings.memory_enabled or not should_extract(message) or not answer.strip():
        return
    task = asyncio.create_task(memory_service.remember_turn(message, answer, conv_id))
    _background.add(task)
    task.add_done_callback(_remember_done)


def _remember_done(task: asyncio.Task) -> None:
    _background.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.warning("长期记忆抽取失败：%s", error)


async def _persist(
    conv_id: str, decision: Decision, citations: Citations, content: str, trace: Trace
) -> None:
    await db.add_assistant_message(
        conv_id,
        content,
        decision.intent,
        {
            "confidence": decision.confidence,
            "reason": decision.reason,
            "sources": _sources_payload(citations),
            "trace": trace.payload(),
        },
    )


def _sources_payload(citations: Citations) -> list[dict]:
    """补上 1 起的编号：模型用 [n]，前端按同一套编号展示。"""
    return [{"index": index, **item} for index, item in enumerate(citations.items, start=1)]


def _meta_payload(decision: Decision, citations: Citations) -> dict:
    return {
        "route": decision.intent,
        "reason": decision.reason,
        "confidence": round(decision.confidence, 3),
        "probe_top1": None,
        "degraded": decision.degraded,
        "sources": _sources_payload(citations),
    }


async def _standalone_question(
    history: list[dict], message: str, step, identity: list[Memory]
) -> tuple[str, str | None]:
    """追问改写成独立问题；失败或不需要改写时原样使用。step 为 None 表示不必改写。"""
    if step is None:
        return message, None
    started = time.perf_counter()
    try:
        raw = await providers.complete_text(
            REWRITE_PROMPT.format(
                history=format_history(history),
                identity=render_identity(identity),
                question=message,
            ),
            settings.llm_classifier_model,
            max_tokens=96,
        )
    except providers.ProviderError as exc:
        log.warning("追问改写失败，按原问题检索：%s", exc)
        step.detail = f"失败，按原问题处理：{exc}"
        step.duration_ms = elapsed_ms(started)
        return message, None

    rewritten = raw.strip().strip("\"'“”「」\n ")
    elapsed = elapsed_ms(started)
    if not rewritten or len(rewritten) > MAX_REWRITE_CHARS or rewritten == message.strip():
        step.detail = "问题已可独立理解，保持原样"
        step.duration_ms = elapsed
        return message, None
    log.info("追问改写：%s -> %s", message, rewritten)
    step.detail = f"{message} → {rewritten}"
    step.duration_ms = elapsed
    return rewritten, rewritten

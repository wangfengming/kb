"""对话编排：理解（意图 + 补全问题）→ agent 执行 → 落库。

理解是一次小模型调用：规则只做寒暄、URL、强制联网这类明确短路，语义交给模型。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from kb.chat import agent, db
from kb.chat.tools import Citations
from kb.chat.utils import (
    GREETING,
    UNDERSTAND_HISTORY_CHARS,
    UNDERSTAND_PROMPT,
    ChatEvent,
    ChatRequest,
    Decision,
    Trace,
    elapsed_ms,
    format_history,
    format_user_context,
    is_question,
    web_allowed,
)
from kb.common.config import settings
from kb.common.service import providers, urltool
from kb.memory import service as memory_service
from kb.memory.service import Memory
from kb.memory.utils import render_identity, should_extract
from kb.memory.utils import summary as memory_summary

log = logging.getLogger(__name__)
MAX_STANDALONE_CHARS = 200

# 后台记忆抽取任务：不留引用的话，任务对象可能被 GC 提前回收
_background: set[asyncio.Task] = set()


@dataclass
class Understanding:
    """一次理解的结果：路由 + 用于检索的独立问题。"""

    decision: Decision
    question: str
    rewritten: bool


async def stream_reply(
    request: ChatRequest,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[ChatEvent]:
    """产出 session → trace → meta → token… → done；断开时不再写助手回答。"""
    conv_id = await db.ensure_conversation(request.conversation_id, request.message)
    yield ChatEvent("session", {"conversation_id": conv_id})

    trace = Trace()
    citations = Citations()
    history = await db.load_history(conv_id)
    user_context = format_user_context(history)
    # 上一轮是闲聊时，当前这句可能是同一话题的续写（"网络小说，玄幻类的"），也要抽
    chat_thread = (
        _is_chat_thread(history)
        and not is_question(request.message)
        and not GREETING.match(request.message)
        and not urltool.extract_url(request.message)
    )

    # 先把这一步推给前端：理解要 1–3 秒，界面必须立刻能看到"思考中"
    intent_step = trace.add("thinking", "判断意图", "正在识别问题类型…")
    yield ChatEvent("trace", trace.payload())

    identity: list[Memory] = []
    try:
        identity = await memory_service.identity()
    except Exception as exc:  # noqa: BLE001 - 记忆是增强项，读不到也要能理解
        log.warning("长期记忆身份读取失败：%s", exc)

    # 先落用户消息，记忆抽取才能尽早与理解/回答并发
    user_message_id: int | None = None
    if not request.regenerate:
        user_message_id = await db.add_user_message(conv_id, request.message, None)
    memory_task = (
        None
        if request.regenerate
        else _start_memory(conv_id, request.message, user_context, force=chat_thread)
    )
    # 重新生成会覆盖上一条回答；只有本次生成成功时才丢弃旧的
    superseded = await db.last_assistant_id(conv_id) if request.regenerate else None

    try:
        understanding = await _understand(
            request.message, history, identity, request.web_mode, intent_step
        )
        question = understanding.question
        if understanding.rewritten:
            trace.add("thinking", "补全问题", f"{request.message} → {question}")
            if user_message_id is not None:
                try:
                    await db.set_rewritten_query(user_message_id, question)
                except Exception as exc:  # noqa: BLE001 - 调试字段，写失败不影响回答
                    log.warning("独立问题落库失败：%s", exc)

        decision = understanding.decision
        if (
            memory_task is None
            and not request.regenerate
            and decision.intent == "chat"
            and not GREETING.match(request.message)
            and (not is_question(request.message) or should_extract(request.message))
        ):
            memory_task = _start_memory(conv_id, request.message, user_context, force=True)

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
        _settle_memory(memory_task, trace)
        await _persist(conv_id, decision, citations, content, trace)
        if superseded is not None:
            await db.delete_message(superseded)
        yield ChatEvent("trace", trace.payload())
        yield ChatEvent("done", {"conversation_id": conv_id, "content": content})
    except providers.ProviderError as exc:
        yield ChatEvent("error", {"message": str(exc)})


# ---------------------------------------------------------------- 理解


async def _understand(
    message: str,
    history: list[dict],
    identity: list[Memory],
    web_mode: str,
    step,
) -> Understanding:
    """规则能确定的短路；其余一次模型调用同时给出意图和独立问题。"""
    started = time.perf_counter()
    rule = _rule_intent(message, web_mode)
    if rule is not None:
        step.detail = f"{rule.reason}，直接路由到 {rule.intent}"
        step.duration_ms = elapsed_ms(started)
        return Understanding(rule, message, False)

    try:
        data = await providers.complete_json(
            UNDERSTAND_PROMPT.format(
                history=format_history(history, UNDERSTAND_HISTORY_CHARS),
                identity=render_identity(identity),
                question=message,
            ),
            settings.llm_classifier_model,
            max_tokens=settings.llm_understand_max_tokens,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("意图理解不可用：%s", exc)
        data = {}
    if not isinstance(data, dict):
        data = {}

    intent = str(data.get("intent") or "").lower()
    if intent not in {"chat", "kb", "web"}:
        intent = "kb"
    try:
        confidence = float(data.get("confidence") or 0.5)
    except (TypeError, ValueError):
        confidence = 0.5
    reason = str(data.get("reason") or "规则兜底")
    raw_standalone = data.get("standalone_question")
    standalone = _clean_standalone(
        raw_standalone if isinstance(raw_standalone, str) else "", message
    )

    step.duration_ms = elapsed_ms(started)
    if intent == "web" and not web_allowed(web_mode):
        step.detail = f"判为 web（{confidence:.2f}）：{reason}；但联网未开启，改为检索知识库"
        decision = Decision("kb", "联网未开启，回退知识库", confidence)
    else:
        step.detail = f"判为 {intent}（置信度 {confidence:.2f}）：{reason}"
        decision = Decision(intent, reason, confidence)
    return Understanding(decision, standalone, standalone != message.strip())


def _clean_standalone(raw: str, original: str) -> str:
    """模型输出兜底：空或过长退回原句；语气是否保持由提示词约束。"""
    text = raw.strip().strip('"“”「」').strip()
    if not text or len(text) > MAX_STANDALONE_CHARS:
        return original
    return text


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
        items, detail = [], "召回失败，本轮不使用记忆"
    trace.add("thinking", "回忆长期记忆", detail, elapsed_ms(started))
    return items


def _start_memory(
    conv_id: str, message: str, context: str, *, force: bool = False
) -> asyncio.Task[tuple[int, int]] | None:
    """抽取与回答并发跑：不占回答时延，又能在收尾时把结果写进轨迹。"""
    if not settings.memory_enabled or not (force or should_extract(message)):
        return None
    task = asyncio.create_task(memory_service.remember_turn(message, conv_id, context))
    _background.add(task)
    task.add_done_callback(_remember_done)
    return task


def _is_chat_thread(history: list[dict]) -> bool:
    """最近一条助手回答是闲聊，说明这轮大概率还在同一话题里。"""
    for item in reversed(history):
        if item["role"] == "assistant":
            return item.get("route") == "chat"
    return False


def _settle_memory(task: asyncio.Task[tuple[int, int]] | None, trace: Trace) -> None:
    """回答收尾时把抽取结果写进轨迹；没跑完就如实说在后台继续。"""
    if task is None:
        return
    if not task.done():
        trace.add("thinking", "长期记忆", "后台整理中，完成后可在记忆页查看")
        return
    if task.cancelled():
        trace.add("thinking", "长期记忆", "整理已取消")
        return
    try:
        added, updated = task.result()
    except Exception:  # noqa: BLE001 - 具体异常已由完成回调记录
        trace.add("thinking", "长期记忆", "整理失败，本轮不记录")
        return
    detail = f"新增 {added} 条，更新 {updated} 条" if added or updated else "没有值得长期保留的信息"
    trace.add("thinking", "长期记忆", detail)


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

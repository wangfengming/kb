"""对话编排：改写 → 意图 → agent loop（工具调用）→ 落库。

这里不是固定流水线：意图只决定「给模型哪些工具」，真正的检索/联网由模型自己决定调用，
每一步都写进 trace 给前端折叠展示。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from kb.chat import db, tools
from kb.chat.tools import Citations
from kb.chat.utils import (
    GREETING,
    INTENT_PROMPT,
    REWRITE_PROMPT,
    Decision,
    Trace,
    format_history,
    history_turns,
    is_followup,
    system_prompt,
)
from kb.common.config import settings
from kb.common.service import providers, urltool

log = logging.getLogger(__name__)
MAX_REWRITE_CHARS = 200
TRACE_FLUSH_MS = 200


@dataclass
class ChatRequest:
    """一次对话请求（已通过接口层校验）。"""

    message: str
    conversation_id: str | None = None
    doc_ids: list[str] | None = None
    web_mode: str = "off"
    regenerate: bool = False


@dataclass
class ChatEvent:
    """SSE 事件；payload 直接序列化成 data。"""

    kind: str
    payload: dict


@dataclass
class _Reply:
    parts: list[str] = field(default_factory=list)
    stopped: bool = False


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

    question, rewritten = await _standalone_question(history, request.message, rewrite_step)
    if not request.regenerate:
        await db.add_user_message(conv_id, request.message, rewritten)
    # 重新生成会覆盖上一条回答；只有本次生成成功时才丢弃旧的
    superseded = await db.last_assistant_id(conv_id) if request.regenerate else None

    reply = _Reply()
    try:
        decision = await _intent(question, request, intent_step)
        yield ChatEvent("trace", trace.payload())
        yield ChatEvent("meta", _meta_payload(decision, citations))

        async for event in _agent_loop(
            question, history, decision, request, trace, citations, reply, is_disconnected
        ):
            yield event
        if reply.stopped:
            return

        # 工具结果在生成过程中才确定，收尾时再补一次 meta，前端引用面板才是全的
        yield ChatEvent("meta", _meta_payload(decision, citations))
        content = "".join(reply.parts)
        await _persist(conv_id, decision, citations, content, trace)
        if superseded is not None:
            await db.delete_message(superseded)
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
        step.duration_ms = _elapsed(started)
        return rule

    intent, confidence, reason = await _classify(question)
    step.duration_ms = _elapsed(started)
    if intent == "web" and not _web_allowed(request.web_mode):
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
    if _web_allowed(web_mode):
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


def _web_allowed(web_mode: str) -> bool:
    """联网是策略层：off 就不给工具，auto/force 才暴露。"""
    return settings.web_search_enabled and bool(settings.deepseek_api_key) and web_mode != "off"


def _tool_names(intent: str, web_mode: str) -> list[str]:
    if intent == "chat":
        return []
    if intent == "kb":
        names = ["search_knowledge"]
        if _web_allowed(web_mode):
            names.append("web_search")
        return names
    if _web_allowed(web_mode):
        return ["web_search", "read_url"]
    return []


# ---------------------------------------------------------------- agent loop


async def _agent_loop(
    question: str,
    history: list[dict],
    decision: Decision,
    request: ChatRequest,
    trace: Trace,
    citations: Citations,
    reply: _Reply,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[ChatEvent]:
    """模型自己决定调什么工具，循环到它给出回答或达到步数上限。

    最后一步强制不带工具，保证一定能收敛出答案并恢复流式输出。
    """
    messages = await _seed_messages(question, history, decision, request, trace, citations)
    if trace.steps:
        yield ChatEvent("trace", trace.payload())
    names = _tool_names(decision.intent, request.web_mode)
    specs = tools.specs_for(names)
    max_steps = max(1, settings.agent_max_steps)

    for step in range(max_steps):
        can_call = bool(specs) and step < max_steps - 1
        round_start = len(reply.parts)
        calls: list[dict] = []
        async for event in _one_round(messages, specs if can_call else None, reply, trace):
            if event.kind == "tool_calls":
                calls = event.payload["calls"]
            else:
                yield event

        if not calls:
            break

        # 这一轮转为工具调用：把已经流出去的文字撤回，改记到轨迹里，避免它混进最终回答
        spoken = "".join(reply.parts[round_start:])
        if spoken:
            del reply.parts[round_start:]
            trace.add("thinking", "模型说明", spoken[:600])
            yield ChatEvent("retract", {})
        messages.append(_assistant_turn(spoken, calls))
        async for event in _run_tools(calls, messages, citations, trace, request.doc_ids):
            yield event


async def _one_round(
    messages: list[dict],
    specs: list[dict] | None,
    reply: _Reply,
    trace: Trace,
) -> AsyncIterator[ChatEvent]:
    """跑一轮模型；推理内容实时进轨迹，正文一律直接流出去。"""
    reasoning: list[str] = []
    last_flush = 0.0

    async for kind, payload in providers.stream_chat_with_tools(messages, specs):
        if kind == "reasoning":
            reasoning.append(str(payload))
            now = time.perf_counter()
            if (now - last_flush) * 1000 >= TRACE_FLUSH_MS:
                last_flush = now
                _set_reasoning(trace, reasoning)
                yield ChatEvent("trace", trace.payload())
        elif kind == "content":
            text = str(payload)
            reply.parts.append(text)
            yield ChatEvent("token", {"text": text})
        elif kind == "tool_calls":
            yield ChatEvent("tool_calls", {"calls": payload})

    if reasoning:
        _set_reasoning(trace, reasoning)
        yield ChatEvent("trace", trace.payload())


async def _run_tools(
    calls: list[dict],
    messages: list[dict],
    citations: Citations,
    trace: Trace,
    doc_ids: list[str] | None,
) -> AsyncIterator[ChatEvent]:
    for call in calls:
        name = call["function"]["name"]
        label = tools.TOOL_LABELS.get(name, name)
        args = _args_label(call["function"]["arguments"])
        # 先推一条"执行中"，工具一结束再推最终耗时：前端能看到这一步正在进行
        step = trace.add("tool", label, f"{args}\n正在执行…")
        yield ChatEvent("trace", trace.payload())

        started = time.perf_counter()
        outcome = await tools.run(name, call["function"]["arguments"], citations, doc_ids)
        step.detail = f"{args}\n{outcome.summary}"
        step.duration_ms = _elapsed(started)
        messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": outcome.text}
        )
        yield ChatEvent("trace", trace.payload())


def _args_label(raw: str) -> str:
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw[:200]
    return "，".join(f"{key}={value}" for key, value in args.items())[:200]


def _assistant_turn(content: str, calls: list[dict]) -> dict:
    return {"role": "assistant", "content": content or None, "tool_calls": calls}


async def _seed_messages(
    question: str,
    history: list[dict],
    decision: Decision,
    request: ChatRequest,
    trace: Trace,
    citations: Citations,
) -> list[dict]:
    """system + 历史 + 本轮问题；用户给了链接就先替他读掉，省一轮工具调用。"""
    messages = [{"role": "system", "content": system_prompt(decision.intent)}]
    messages.extend(history_turns(history))
    messages.append({"role": "user", "content": question})

    url = urltool.extract_url(question)
    if not url or "read_url" not in _tool_names(decision.intent, request.web_mode):
        return messages

    call_id = "seed-read-url"
    args = json.dumps({"url": url}, ensure_ascii=False)
    started = time.perf_counter()
    outcome = await tools.run("read_url", args, citations, request.doc_ids)
    trace.add("tool", "读取链接", f"{url}\n{outcome.summary}", _elapsed(started))
    call = {"id": call_id, "type": "function", "function": {"name": "read_url", "arguments": args}}
    messages.append(
        _assistant_turn("", [call])
    )
    messages.append({"role": "tool", "tool_call_id": call_id, "content": outcome.text})
    return messages


def _set_reasoning(trace: Trace, parts: list[str]) -> None:
    """推理内容边到边覆盖同一条步骤，前端只做替换。"""
    text = "".join(parts).strip()
    for step in trace.steps:
        if step.title == "模型推理":
            step.detail = text
            return
    trace.add("thinking", "模型推理", text)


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


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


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
    history: list[dict], message: str, step
) -> tuple[str, str | None]:
    """追问改写成独立问题；失败或不需要改写时原样使用。step 为 None 表示不必改写。"""
    if step is None:
        return message, None
    started = time.perf_counter()
    try:
        raw = await providers.complete_text(
            REWRITE_PROMPT.format(history=format_history(history), question=message),
            settings.llm_classifier_model,
            max_tokens=96,
        )
    except providers.ProviderError as exc:
        log.warning("追问改写失败，按原问题检索：%s", exc)
        step.detail = f"失败，按原问题处理：{exc}"
        step.duration_ms = _elapsed(started)
        return message, None

    rewritten = raw.strip().strip("\"'“”「」\n ")
    elapsed = _elapsed(started)
    if not rewritten or len(rewritten) > MAX_REWRITE_CHARS or rewritten == message.strip():
        step.detail = "问题已可独立理解，保持原样"
        step.duration_ms = elapsed
        return message, None
    log.info("追问改写：%s -> %s", message, rewritten)
    step.detail = f"{message} → {rewritten}"
    step.duration_ms = elapsed
    return rewritten, rewritten


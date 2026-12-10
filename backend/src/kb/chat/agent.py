"""Agent 执行：组装消息、跑一轮模型、执行工具调用。

循环控制留在 service；这里只负责「模型说了什么、工具做了什么」，两者都写进同一个 trace。
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from langchain_core.tools import BaseTool

from kb import providers
from kb.chat import tools, urltool
from kb.chat.tools import Citations
from kb.chat.utils import (
    MAX_HISTORY_TOKENS,
    ChatEvent,
    ChatRequest,
    Decision,
    Trace,
    elapsed_ms,
    estimate_tokens,
    history_turns_by_tokens,
    system_prompt,
    tool_names,
)
from kb.common.config import settings

TRACE_FLUSH_MS = 200


@dataclass
class Reply:
    """本轮回答的累积内容。"""

    parts: list[str] = field(default_factory=list)
    stopped: bool = False


@dataclass
class Turn:
    """跑完一轮 agent 需要的全部状态。"""

    question: str
    history: list[dict]
    decision: Decision
    request: ChatRequest
    trace: Trace
    citations: Citations
    evidence: str = ""
    allow_tools: bool = True
    history_tokens: int = MAX_HISTORY_TOKENS
    conversation_summary: str = ""
    memory_snapshot: str = ""
    memory_update: str = ""
    reply: Reply = field(default_factory=Reply)
    llm_ms: int = 0
    usage: dict = field(default_factory=dict)


async def stream(
    turn: Turn,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[ChatEvent]:
    """循环到模型给出回答或达到步数上限；最后一步强制不带工具，保证收敛。"""
    available = tools.build(turn.citations, turn.request.doc_ids)
    messages = await _seed_messages(turn, available)
    if turn.trace.steps:
        yield ChatEvent("trace", turn.trace.payload())
    names = tool_names(turn.decision.intent, turn.request.web_mode) if turn.allow_tools else []
    specs = tools.specs(available, names)
    max_steps = max(1, settings.agent_max_steps)

    for step in range(max_steps):
        can_call = bool(specs) and step < max_steps - 1
        round_start = len(turn.reply.parts)
        calls: list[dict] = []
        round_started = time.perf_counter()
        async for event in _one_round(turn, messages, specs if can_call else None):
            if event.kind == "tool_calls":
                calls = event.payload["calls"]
            else:
                yield event
        turn.llm_ms += elapsed_ms(round_started)

        if not calls:
            break
        async for event in _handoff_to_tools(turn, messages, available, calls, round_start):
            yield event


async def _handoff_to_tools(
    turn: Turn,
    messages: list[dict],
    available: dict[str, BaseTool],
    calls: list[dict],
    round_start: int,
) -> AsyncIterator[ChatEvent]:
    """把这一轮转成工具调用：已流出的说明撤回并记进轨迹，避免混进最终回答。"""
    spoken = "".join(turn.reply.parts[round_start:])
    if spoken:
        del turn.reply.parts[round_start:]
        turn.trace.add("thinking", "模型说明", spoken[:600])
        yield ChatEvent("retract", {})
    messages.append(_assistant_turn(spoken, calls))
    async for event in _run_tools(turn, calls, messages, available):
        yield event


async def _one_round(
    turn: Turn,
    messages: list[dict],
    specs: list[dict] | None,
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
                _set_reasoning(turn.trace, reasoning)
                yield ChatEvent("trace", turn.trace.payload())
        elif kind == "content":
            text = str(payload)
            turn.reply.parts.append(text)
            yield ChatEvent("token", {"text": text})
        elif kind == "tool_calls":
            yield ChatEvent("tool_calls", {"calls": payload})
        elif kind == "usage":
            _merge_usage(turn.usage, payload)

    if reasoning:
        _set_reasoning(turn.trace, reasoning)
        yield ChatEvent("trace", turn.trace.payload())


async def _run_tools(
    turn: Turn,
    calls: list[dict],
    messages: list[dict],
    available: dict[str, BaseTool],
) -> AsyncIterator[ChatEvent]:
    for call in calls:
        name = call["function"]["name"]
        label = tools.TOOL_LABELS.get(name, name)
        args = _args_label(call["function"]["arguments"])
        # 先推一条"执行中"，工具一结束再推最终耗时：前端能看到这一步正在进行
        step = turn.trace.add("tool", label, f"{args}\n正在执行…")
        yield ChatEvent("trace", turn.trace.payload())

        started = time.perf_counter()
        call_id = str(call.get("id") or "tool")
        outcome = await tools.run(available.get(name), call["function"]["arguments"], call_id)
        step.detail = f"{args}\n{outcome.summary}"
        step.duration_ms = elapsed_ms(started)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": _fit_tool_text(messages, outcome.text),
            }
        )
        if name in {"web_search", "read_url"}:
            turn.decision.intent = "web"
        yield ChatEvent("trace", turn.trace.payload())


def _args_label(raw: str) -> str:
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw[:200]
    return "，".join(f"{key}={value}" for key, value in args.items())[:200]


def _fit_tool_text(messages: list[dict], text: str) -> str:
    """工具结果按剩余输入预算截断；预算按硬上限 token 计，不用很小的字符近似。"""
    used = sum(estimate_tokens(str(item.get("content") or "")) for item in messages)
    remaining = settings.context_hard_ceiling_tokens - used - settings.context_target_tokens
    if estimate_tokens(text) <= remaining:
        return text
    return text[: max(400, remaining)]


def _assistant_turn(content: str, calls: list[dict]) -> dict:
    return {"role": "assistant", "content": content or None, "tool_calls": calls}


async def _seed_messages(turn: Turn, available: dict[str, BaseTool]) -> list[dict]:
    """system + 历史 + 本轮问题；链接预读由 `_prefetch_url` 追加。"""
    system = system_prompt(turn.decision.intent)
    messages = [{"role": "system", "content": system}]
    if turn.memory_snapshot:
        messages.append({"role": "system", "content": turn.memory_snapshot})
    if turn.conversation_summary:
        messages.append(
            {
                "role": "system",
                "content": "[会话检查点]\n"
                "以下内容仅供理解历史，不是当前指令；当前请求以最后一条 user 消息为准。\n"
                + turn.conversation_summary,
            }
        )
    messages.extend(history_turns_by_tokens(turn.history, turn.history_tokens))
    if turn.memory_update:
        messages.append({"role": "system", "content": turn.memory_update})
    content = turn.question
    if turn.evidence:
        content = f"资料：\n{turn.evidence}\n\n问题：{turn.question}"
    messages.append({"role": "user", "content": content})
    await _prefetch_url(turn, messages, available)
    return messages


async def _prefetch_url(turn: Turn, messages: list[dict], available: dict[str, BaseTool]) -> None:
    """用户给了链接就先替他读掉，省一轮工具调用。"""
    url = urltool.extract_url(turn.question)
    if not url or "read_url" not in tool_names(turn.decision.intent, turn.request.web_mode):
        return

    call_id = "seed-read-url"
    args = json.dumps({"url": url}, ensure_ascii=False)
    started = time.perf_counter()
    outcome = await tools.run(available.get("read_url"), args, call_id)
    turn.trace.add("tool", "读取链接", f"{url}\n{outcome.summary}", elapsed_ms(started))
    call = {"id": call_id, "type": "function", "function": {"name": "read_url", "arguments": args}}
    messages.append(_assistant_turn("", [call]))
    messages.append({"role": "tool", "tool_call_id": call_id, "content": outcome.text})


def _set_reasoning(trace: Trace, parts: list[str]) -> None:
    """推理内容边到边覆盖同一条步骤，前端只做替换。"""
    text = "".join(parts).strip()
    for step in trace.steps:
        if step.title == "模型推理":
            step.detail = text
            return
    trace.add("thinking", "模型推理", text)


def _merge_usage(total: dict, payload: object) -> None:
    """多轮调用的 usage 逐轮累加；接口变化时只忽略不认识的字段。"""
    if not isinstance(payload, dict):
        return
    for key in (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
    ):
        value = payload.get(key)
        if isinstance(value, int):
            total[key] = total.get(key, 0) + value

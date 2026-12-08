"""Agent 执行：组装消息、跑一轮模型、执行工具调用。

循环控制留在 service；这里只负责「模型说了什么、工具做了什么」，两者都写进同一个 trace。
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from kb.chat import tools
from kb.chat.tools import Citations
from kb.chat.utils import (
    ChatEvent,
    ChatRequest,
    Decision,
    Trace,
    elapsed_ms,
    history_turns,
    system_prompt,
    tool_names,
)
from kb.common.config import settings
from kb.common.service import providers, urltool
from kb.memory.service import Memory
from kb.memory.utils import render_for_prompt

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
    memories: list[Memory]
    reply: Reply = field(default_factory=Reply)


async def stream(
    turn: Turn,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[ChatEvent]:
    """模型自己决定调什么工具，循环到它给出回答或达到步数上限。

    最后一步强制不带工具，保证一定能收敛出答案并恢复流式输出。
    """
    messages = await _seed_messages(turn)
    if turn.trace.steps:
        yield ChatEvent("trace", turn.trace.payload())
    specs = tools.specs_for(tool_names(turn.decision.intent, turn.request.web_mode))
    max_steps = max(1, settings.agent_max_steps)

    for step in range(max_steps):
        can_call = bool(specs) and step < max_steps - 1
        round_start = len(turn.reply.parts)
        calls: list[dict] = []
        async for event in _one_round(turn, messages, specs if can_call else None):
            if event.kind == "tool_calls":
                calls = event.payload["calls"]
            else:
                yield event

        if not calls:
            break

        # 这一轮转为工具调用：把已经流出去的文字撤回，改记到轨迹里，避免它混进最终回答
        spoken = "".join(turn.reply.parts[round_start:])
        if spoken:
            del turn.reply.parts[round_start:]
            turn.trace.add("thinking", "模型说明", spoken[:600])
            yield ChatEvent("retract", {})
        messages.append(_assistant_turn(spoken, calls))
        async for event in _run_tools(turn, calls, messages):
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

    if reasoning:
        _set_reasoning(turn.trace, reasoning)
        yield ChatEvent("trace", turn.trace.payload())


async def _run_tools(
    turn: Turn,
    calls: list[dict],
    messages: list[dict],
) -> AsyncIterator[ChatEvent]:
    for call in calls:
        name = call["function"]["name"]
        label = tools.TOOL_LABELS.get(name, name)
        args = _args_label(call["function"]["arguments"])
        # 先推一条"执行中"，工具一结束再推最终耗时：前端能看到这一步正在进行
        step = turn.trace.add("tool", label, f"{args}\n正在执行…")
        yield ChatEvent("trace", turn.trace.payload())

        started = time.perf_counter()
        outcome = await tools.run(
            name, call["function"]["arguments"], turn.citations, turn.request.doc_ids
        )
        step.detail = f"{args}\n{outcome.summary}"
        step.duration_ms = elapsed_ms(started)
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": outcome.text})
        yield ChatEvent("trace", turn.trace.payload())


def _args_label(raw: str) -> str:
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw[:200]
    return "，".join(f"{key}={value}" for key, value in args.items())[:200]


def _assistant_turn(content: str, calls: list[dict]) -> dict:
    return {"role": "assistant", "content": content or None, "tool_calls": calls}


async def _seed_messages(turn: Turn) -> list[dict]:
    """system + 历史 + 本轮问题；用户给了链接就先替他读掉，省一轮工具调用。"""
    system = system_prompt(turn.decision.intent)
    memory_block = render_for_prompt(turn.memories)
    if memory_block:
        system = f"{system}\n\n{memory_block}"
    messages = [{"role": "system", "content": system}]
    messages.extend(history_turns(turn.history))
    messages.append({"role": "user", "content": turn.question})

    url = urltool.extract_url(turn.question)
    if not url or "read_url" not in tool_names(turn.decision.intent, turn.request.web_mode):
        return messages

    call_id = "seed-read-url"
    args = json.dumps({"url": url}, ensure_ascii=False)
    started = time.perf_counter()
    outcome = await tools.run("read_url", args, turn.citations, turn.request.doc_ids)
    turn.trace.add("tool", "读取链接", f"{url}\n{outcome.summary}", elapsed_ms(started))
    call = {"id": call_id, "type": "function", "function": {"name": "read_url", "arguments": args}}
    messages.append(_assistant_turn("", [call]))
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

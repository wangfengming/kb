"""DeepSeek Flash Responses 协议：把授权工具按需追加到当前生成的历史。"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

from openai.types.responses import ResponseFunctionToolCall, ResponseToolSearchCall

from kb.common import observability
from kb.common.errors import ProviderError

if TYPE_CHECKING:
    from openai import AsyncOpenAI, AsyncStream
    from openai.types.responses import Response, ResponseInputParam, ResponseStreamEvent, ToolParam

_SEARCH_TOOL = {
    "type": "tool_search",
    "execution": "client",
    "description": "加载本轮授权工具的完整定义。需要调用尚未加载的工具时先搜索，可一次加载多个。",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "准确的工具名，多个名字用空格分隔"},
        },
        "required": ["query"],
    },
}
_TOOL_NAMES = re.compile(r"\b[a-z][a-z0-9_]*\b", re.ASCII)


@dataclass
class _ToolSearch:
    """从本轮历史恢复发现进度，schema 只追加一次。"""

    available: dict[str, dict]
    loaded: set[str] = field(default_factory=set)
    attempts: int = 0
    empty_results: int = 0

    @classmethod
    def from_history(cls, specs: list[dict] | None, messages: list[dict]) -> _ToolSearch:
        available = {
            spec["function"]["name"]: {**spec["function"], "type": "function"}
            for spec in specs or ()
        }
        search = cls(available)
        for message in messages:
            if message.get("type") == "tool_search_output":
                search.attempts += 1
                search.loaded.update(tool["name"] for tool in message["tools"])
                search.empty_results = 0 if message["tools"] else search.empty_results + 1
        if available:
            scope = {
                "role": "system",
                "content": "本轮可加载的工具：" + "、".join(available) + "。"
                "需要尚未加载的工具时，用 tool_search 搜索工具名；已加载的工具直接调用。",
            }
            if scope not in messages:
                messages.append(scope)
        return search

    def append(self, messages: list[dict], call: ResponseToolSearchCall) -> None:
        """按已授权的精确名称取定义，接受空结果供模型调整。"""
        if not call.call_id or call.execution != "client":
            raise ProviderError("模型返回了无效的工具搜索请求")
        arguments = call.arguments
        query = arguments.get("query") if isinstance(arguments, dict) else None
        names = _TOOL_NAMES.findall(query.lower()) if isinstance(query, str) else ()
        matched = [
            name
            for name in dict.fromkeys(names)
            if name in self.available and name not in self.loaded
        ]
        self.loaded.update(matched)
        self.attempts += 1
        self.empty_results = 0 if matched else self.empty_results + 1
        messages.extend(
            [
                {
                    "type": "tool_search_call",
                    "execution": "client",
                    "call_id": call.call_id,
                    "arguments": arguments,
                },
                {
                    "type": "tool_search_output",
                    "execution": "client",
                    "call_id": call.call_id,
                    "tools": [self.available[name] for name in matched],
                },
            ]
        )

    def replay(
        self, messages: list[dict], discoveries: list[ResponseToolSearchCall], draft: str
    ) -> bool:
        """空结果允许模型纠正一次，且一批请求不得跨过剩余名额。"""
        remaining = len(self.available) + 1 - self.attempts
        if not self.available or not discoveries or len(discoveries) > remaining:
            return False
        if self.empty_results >= 2:
            return False
        if draft:
            messages.append({"role": "assistant", "content": draft})
        for discovery in discoveries:
            self.append(messages, discovery)
        return True


@dataclass
class _Round:
    response: Response | None = None
    text: list[str] = field(default_factory=list)


async def stream(
    client: AsyncOpenAI,
    model: str,
    temperature: float,
    messages: list[dict],
    tools: list[dict] | None,
) -> AsyncGenerator[tuple[str, object], None]:
    """原地追加发现记录，以便下一次工具执行后原样回放。"""
    search = _ToolSearch.from_history(tools, messages)
    request = _Request(client, model, temperature, "auto" if tools or search.loaded else "none")
    while True:
        result = _Round()
        async with aclosing(request.stream(messages, result)) as events:
            async for event in events:
                yield event
        calls, discoveries = _tool_calls(result.response)
        if not (calls or discoveries):
            return
        if request.tool_choice == "none":
            raise ProviderError("模型在禁用工具时仍返回了工具调用")
        loaded = search.loaded.intersection(search.available)
        ready_calls = [_call_payload(call, loaded) for call in calls] if tools else []
        draft = "" if calls else "".join(result.text)
        replay = search.replay(messages, discoveries, draft)
        if ready_calls:
            yield "tool_calls", ready_calls
            return
        if result.text:
            yield "discard_draft", None
        if not replay:
            # 优先用尾部指令收敛。供应商的 none 可能会改变工具前缀，留到模型仍执意调用时使用。
            request.tool_choice = "none"


def _tool_calls(
    response: Response | None,
) -> tuple[list[ResponseFunctionToolCall], list[ResponseToolSearchCall]]:
    """截断响应的参数可能还没写完，只有已完成的响应才交付工具调用。"""
    items = response.output if response and response.status == "completed" else ()
    return (
        [item for item in items if isinstance(item, ResponseFunctionToolCall)],
        [item for item in items if isinstance(item, ResponseToolSearchCall)],
    )


@dataclass
class _Request:
    client: AsyncOpenAI
    model: str
    temperature: float
    tool_choice: Literal["auto", "none"] = "auto"

    async def stream(
        self, messages: list[dict], result: _Round
    ) -> AsyncGenerator[tuple[str, object], None]:
        """以终态事件为准，断流时不交付半个工具调用。"""
        span = observability.open_span("deepseek.responses", as_type="generation")
        span.update(model=self.model)
        try:
            async with await self._open(messages) as events:
                async for event in events:
                    if event.type == "response.output_text.delta":
                        result.text.append(event.delta)
                        yield "content", event.delta
                    elif event.type in {"response.completed", "response.incomplete"}:
                        result.response = event.response
                        yield "usage", _usage(event.response, span)
                        if event.type == "response.incomplete":
                            raise ProviderError("模型回答未生成完整，请重试")
                        return
                    elif event.type in {"response.failed", "error"}:
                        raise ProviderError("模型服务未完成回答")
            raise ProviderError("模型流在完成前断开")
        finally:
            span.close()

    async def _open(self, messages: list[dict]) -> AsyncStream[ResponseStreamEvent]:
        # DeepSeek 的客户端搜索接受 description 和 parameters，SDK 类型未覆盖这两个扩展字段。
        return await self.client.responses.create(
            model=self.model,
            input=cast("ResponseInputParam", _input_items(messages)),
            tools=cast("list[ToolParam]", [_SEARCH_TOOL]),
            tool_choice=self.tool_choice,
            reasoning={"effort": "none"},
            temperature=self.temperature,
            stream=True,
        )


def _input_items(messages: list[dict]) -> list[dict]:
    """保留历史位置，把应用的工具消息转为 Responses 输入项。"""
    items: list[dict] = []
    for message in messages:
        if "type" in message:
            items.append(message)
            continue
        content = message.get("content") or ""
        if message["role"] == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message["tool_call_id"],
                    "output": content,
                }
            )
            continue
        if content:
            items.append({"role": message["role"], "content": content})
        items.extend(_function_item(call) for call in message.get("tool_calls", ()))
    return items


def _function_item(call: dict) -> dict:
    function = call["function"]
    arguments = function["arguments"] or "{}"
    try:
        json.loads(arguments)
    except json.JSONDecodeError:
        # 参数错误由工具执行层据实返回；回放时保留调用和结果的配对。
        arguments = "{}"
    return {
        "type": "function_call",
        "call_id": call["id"],
        "name": function["name"],
        "arguments": arguments,
    }


def _call_payload(call: ResponseFunctionToolCall, loaded: set[str]) -> dict:
    """把业务工具调用交还现有 agent 执行。"""
    return {
        "id": call.call_id,
        "type": "function",
        "function": {"name": call.name, "arguments": call.arguments},
        "schema_loaded": call.name in loaded,
    }


def _usage(response: Response, span: observability.SpanHandle) -> dict[str, int]:
    if (usage := response.usage) is None:
        return {}
    details = getattr(usage, "input_tokens_details", None)
    hit = getattr(details, "cached_tokens", 0) or 0
    miss = max(0, usage.input_tokens - hit)
    calls, discoveries = _tool_calls(response)
    span.update(
        usage_details={
            "input": miss,
            "input_cache_read": hit,
            "output": usage.output_tokens,
            "total": usage.total_tokens,
        },
        metadata={
            "cache_read_input_tokens": hit,
            "tool_search_calls": len(discoveries),
            "function_calls": len(calls),
        },
    )
    return {
        "prompt_tokens": usage.input_tokens,
        "completion_tokens": usage.output_tokens,
        "total_tokens": usage.total_tokens,
        "prompt_cache_hit_tokens": hit,
        "prompt_cache_miss_tokens": miss,
    }

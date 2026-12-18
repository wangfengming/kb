"""对话模型接入：DeepSeek 构造、流式事件、token 用量与补全。

所有 LLM 调用都从这里取模型，避免 temperature / timeout / max_tokens 散在调用方；
DeepSeek 的缓存命中字段不在 OpenAI 的 usage 结构里，这里单独保留原始 usage。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator, Sequence
from contextlib import aclosing
from functools import cache
from typing import Any, cast
from urllib.parse import urlsplit

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.messages.utils import convert_to_messages
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_deepseek import ChatDeepSeek
from pydantic import SecretStr

from kb.common import observability
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.common.utils.messages import text_of
from kb.providers import responses

STUB_REPLY = (
    "【stub 模型】本地链路已通，检索结果见右侧引用。\n\n"
    "收到问题：{question}\n\n"
    "配置 DEEPSEEK_API_KEY 并将 LLM_PROVIDER 设为 deepseek 后，由真实模型作答。"
)


class _DeepSeekChat(ChatDeepSeek):
    """把原始 usage 留在消息上：缓存命中字段不在 LangChain 的标准结构里。"""

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict,
        default_chunk_class: type,
        base_generation_info: dict | None,
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if generation is not None and chunk.get("usage"):
            generation.message.response_metadata["token_usage"] = chunk["usage"]
        return generation


class StubChatModel(BaseChatModel):
    """无 KEY 时的本地模型：保留流式与工具绑定，全链路和测试都能跑。"""

    @property
    def _llm_type(self) -> str:
        return "kb-stub"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        # stub 不会真的调用工具；这里只让 bind_tools 链路可用
        return cast("Runnable[LanguageModelInput, AIMessage]", self)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=_stub_text(messages)))]
        )

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        text = _stub_text(messages)
        for start in range(0, len(text), 12):
            await asyncio.sleep(0.01)
            # noinspection argument-list
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=text[start : start + 12]))
            if run_manager:
                await run_manager.on_llm_new_token(chunk.text, chunk=chunk)
            yield chunk


def _stub_text(messages: list[BaseMessage]) -> str:
    raw = next((text_of(item) for item in reversed(messages) if isinstance(item, HumanMessage)), "")
    question = raw.rsplit("问题：", 1)[-1] if "问题：" in raw else raw
    return STUB_REPLY.format(question=question)


def to_messages(messages: list[dict]) -> list[BaseMessage]:
    """OpenAI 格式 dict 转 LangChain 消息；工具调用与工具结果都能转。"""
    return convert_to_messages([_safe_message(item) for item in messages])


def _safe_message(item: dict) -> dict:
    """模型给的参数可能不是合法 JSON：历史里换成空对象，避免下一轮转换直接抛错。

    本轮执行仍用原始字符串，工具层会返回“参数不是合法 JSON”，让模型重新调用。
    """
    calls = item.get("tool_calls")
    if item.get("role") != "assistant" or not isinstance(calls, list):
        return item
    safe_calls: list[dict] = []
    for call in calls:
        function = dict(call.get("function") or {})
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                json.loads(arguments)
            except json.JSONDecodeError:
                function["arguments"] = "{}"
        safe_calls.append({**call, "function": function})
    return {**item, "tool_calls": safe_calls}


def token_usage(message: BaseMessage | None) -> dict[str, int]:
    """归一 token 用量；无用量时返回空字典，调用方不必区分供应商。"""
    if message is None:
        return {}
    meta: dict = dict(getattr(message, "usage_metadata", None) or {})
    details: dict = dict(meta.get("input_token_details") or {})
    vendor: dict = dict((message.response_metadata or {}).get("token_usage") or {})
    prompt = _as_int(meta.get("input_tokens")) or _as_int(vendor.get("prompt_tokens"))
    completion = _as_int(meta.get("output_tokens")) or _as_int(vendor.get("completion_tokens"))
    cache_hit = _as_int(details.get("cache_read")) or _as_int(vendor.get("prompt_cache_hit_tokens"))
    if not (prompt or completion):
        return {}
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "prompt_cache_hit_tokens": cache_hit,
        "prompt_cache_miss_tokens": _as_int(vendor.get("prompt_cache_miss_tokens"))
        or max(0, prompt - cache_hit),
    }


def tool_calls_of(message: BaseMessage) -> list[dict]:
    """工具调用转回 OpenAI 格式，保持 agent 内部消息结构不变。"""
    calls: list[dict] = []
    valid = getattr(message, "tool_calls", None) or []
    invalid = getattr(message, "invalid_tool_calls", None) or []
    for index, call in enumerate(valid):
        calls.append(_call_payload(call.get("id"), call.get("name"), call.get("args"), index))
    for offset, call in enumerate(invalid):
        calls.append(
            _call_payload(
                call.get("id"),
                call.get("name"),
                call.get("args"),
                len(valid) + offset,
            )
        )
    return calls


def _call_payload(call_id: object, name: object, args: object, index: int) -> dict:
    """工具调用归一：id 与 name 只认字符串，缺失时按序号补，不把任意对象 str 成垃圾。"""
    raw = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
    return {
        "id": call_id if isinstance(call_id, str) and call_id else f"call_{index}",
        "type": "function",
        "function": {"name": name if isinstance(name, str) else "", "arguments": raw},
    }


def error_message(exc: Exception) -> str:
    """把模型异常转成可直接展示的中文；截断过长响应并抹掉密钥。"""
    status = getattr(exc, "status_code", None)
    detail = str(exc).strip()[:300] or exc.__class__.__name__
    if settings.deepseek_api_key:
        detail = detail.replace(settings.deepseek_api_key, "***")
    if isinstance(status, int):
        return f"模型服务错误 {status}: {detail}"
    return f"模型调用失败：{detail}"


# 真实模型持有 HTTP 连接池；退出时按实例关闭，stub 不在其中
_instances: list[_DeepSeekChat] = []
# 退出阶段关完之后不再重建：后台任务仍可能起新的模型调用，重建的连接池没人回收
_closed = False


@cache
def _build(
    model: str,
    temperature: float,
    max_tokens: int | None,
    timeout: float | None,
    max_retries: int,
) -> BaseChatModel:
    if _closed:
        raise ProviderError("模型已关闭，进程正在退出")
    if settings.llm_provider == "stub":
        return StubChatModel()
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY")
    # 一律用 pydantic 字段名（model_name / api_base / request_timeout），不用 alias
    # （model / base_url / timeout）：运行时等价，但 alias 在 IDE 合成的签名里对不上
    model_instance = _DeepSeekChat(
        model_name=model,
        api_key=SecretStr(settings.deepseek_api_key),
        api_base=settings.llm_base_url.rstrip("/"),
        temperature=temperature,
        max_tokens=max_tokens,
        request_timeout=timeout,
        max_retries=max_retries,
        # Flash 原生模型名默认开启思考，显式关闭以延续旧兼容名的行为。
        extra_body={"thinking": {"type": "disabled"}} if model == "deepseek-flash" else None,
        # DeepSeek 的缓存命中字段只在原始 usage 里，必须显式打开流式用量
        stream_usage=True,
    )
    _instances.append(model_instance)
    return model_instance


def chat_model(
    model: str,
    *,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    timeout: float | None = None,
    max_retries: int = 2,
) -> BaseChatModel:
    """按参数缓存模型实例：同一个配置只建一次客户端，复用连接池。"""
    return _build(model, temperature, max_tokens, timeout, max_retries)


async def close_models() -> None:
    """进程退出时释放每个模型自带的连接池并清空缓存；之后不再重建。"""
    global _closed
    _closed = True
    for model in _instances:
        # root_async_client 在 langchain 里标注是 Any，实际是 AsyncOpenAI；未初始化时跳过
        client = model.root_async_client
        if client is not None:
            await client.close()
    _instances.clear()
    _build.cache_clear()


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


async def stream_chat_with_tools(
    messages: list[dict],
    tools: list[dict] | None = None,
    model: str | None = None,
    temperature: float | None = None,
) -> AsyncGenerator[tuple[str, object]]:
    """流式生成正文和工具事件。Flash 通过 Responses 在消息尾部加载工具。

    tools=None 时模型只能回答，不能再调工具，用于强制收敛。
    temperature 显式传入时覆盖全局生成温度；评测传 0 保证重复跑可比。
    """
    model = model or settings.llm_model
    temperature = settings.llm_temperature if temperature is None else temperature
    chat = chat_model(model, temperature=temperature, timeout=settings.llm_request_timeout_s)
    if _uses_responses(model) and isinstance(chat, _DeepSeekChat):
        try:
            async with aclosing(
                responses.stream(chat.root_async_client, model, temperature, messages, tools)
            ) as events:
                async for event in events:
                    yield event
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一转成可展示的 ProviderError
            raise ProviderError(error_message(exc)) from exc
        return

    async with aclosing(_stream_chat_completions(chat, messages, tools)) as events:
        async for event in events:
            yield event


def _uses_responses(model: str) -> bool:
    if model != "deepseek-flash":
        return False
    enabled = settings.llm_deferred_tools
    if enabled is not None:
        return enabled
    return urlsplit(settings.llm_base_url).hostname == "api.deepseek.com"


async def _stream_chat_completions(
    chat: BaseChatModel, messages: list[dict], tools: list[dict] | None
) -> AsyncGenerator[tuple[str, object]]:
    """供本地 stub 和其他模型沿用 Chat Completions 工具绑定。"""
    bound = chat.bind_tools(tools) if tools else chat
    accumulated: AIMessageChunk | None = None

    try:
        async for chunk in bound.astream(
            to_messages(messages), config=observability.langchain_config()
        ):
            if isinstance(chunk, AIMessageChunk):
                accumulated = chunk if accumulated is None else accumulated + chunk
            for event in _chunk_events(chunk):
                yield event
    except Exception as exc:  # noqa: BLE001 - 统一转成可展示的 ProviderError
        raise ProviderError(error_message(exc)) from exc

    if accumulated is not None and accumulated.response_metadata.get("finish_reason") in {
        "length",
        "content_filter",
    }:
        raise ProviderError("模型回答未生成完整，请重试")
    calls = tool_calls_of(accumulated) if accumulated is not None else []
    if calls:
        yield "tool_calls", calls


def _chunk_events(chunk: BaseMessage) -> Iterator[tuple[str, object]]:
    """一条流式分片 → 零到多条事件；正文与推理分开，用量单独透出。"""
    reasoning = chunk.additional_kwargs.get("reasoning_content")
    if reasoning:
        yield "reasoning", str(reasoning)
    text = text_of(chunk)
    if text:
        yield "content", text
    usage = token_usage(chunk)
    if usage:
        yield "usage", usage


async def complete_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
    """单轮纯文本补全，生成被截断或内容被过滤时抛出 ProviderError。"""
    if settings.llm_provider == "stub":
        return ""
    chat = chat_model(
        model or settings.llm_classifier_model,
        temperature=0,
        max_tokens=max_tokens,
        timeout=settings.llm_request_timeout_s,
        max_retries=1,
    )
    try:
        message = await chat.ainvoke(prompt, config=observability.langchain_config())
    except Exception as exc:  # noqa: BLE001 - 统一转成可展示的 ProviderError
        raise ProviderError(error_message(exc)) from exc
    if message.response_metadata.get("finish_reason") in {"length", "content_filter"}:
        raise ProviderError("模型未完成文本生成")
    return text_of(message).strip()

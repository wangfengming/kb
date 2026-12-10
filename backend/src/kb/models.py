"""对话模型工厂：统一 DeepSeek 的构造、流式事件与 token 用量。

所有 LLM 调用都从这里取模型，避免 temperature / timeout / max_tokens 散在调用方；
DeepSeek 的缓存命中字段不在 OpenAI 的 usage 结构里，这里单独保留原始 usage。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from functools import cache
from typing import Any, cast

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.messages.utils import convert_to_messages
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_deepseek import ChatDeepSeek
from pydantic import SecretStr

from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.common.utils.messages import text_of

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
    cache = _as_int(details.get("cache_read")) or _as_int(vendor.get("prompt_cache_hit_tokens"))
    if not (prompt or completion):
        return {}
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "prompt_cache_hit_tokens": cache,
        "prompt_cache_miss_tokens": _as_int(vendor.get("prompt_cache_miss_tokens"))
        or max(0, prompt - cache),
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
    raw = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
    return {
        "id": str(call_id or f"call_{index}"),
        "type": "function",
        "function": {"name": str(name or ""), "arguments": raw},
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
_instances: list[BaseChatModel] = []


@cache
def _build(
    model: str,
    temperature: float,
    max_tokens: int | None,
    timeout: float | None,
    max_retries: int,
) -> BaseChatModel:
    if settings.llm_provider == "stub":
        return StubChatModel()
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY")
    # pydantic 模型字段名是 model_name，alias 为 model；用字段名让 mypy 能校验
    model_instance = _DeepSeekChat(
        model_name=model,
        api_key=SecretStr(settings.deepseek_api_key),
        base_url=settings.llm_base_url.rstrip("/"),
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        max_retries=max_retries,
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
    """进程退出时释放模型自带的连接池；未被缓存的配置无需关闭。"""
    for model in _instances:
        client = getattr(model, "root_async_client", None)
        if client is not None:
            await client.close()
    _instances.clear()
    _build.cache_clear()


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0

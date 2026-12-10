import asyncio

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from pydantic import SecretStr

from kb import models, providers
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.common.utils.messages import text_of


def test_stub_stream_echoes_question_without_usage():
    async def collect() -> str:
        chunks: list[str] = []
        async for chunk in models.StubChatModel().astream(
            [HumanMessage(content="资料：无\n\n问题：你好")]
        ):
            chunks.append(text_of(chunk))
        return "".join(chunks)

    text = asyncio.run(collect())

    assert text.startswith("【stub 模型】")
    assert "收到问题：你好" in text


def test_token_usage_keeps_deepseek_cache_fields():
    message = AIMessage(
        content="",
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 10,
            "total_tokens": 110,
            "input_token_details": {"cache_read": 60},
        },
        response_metadata={
            "token_usage": {"prompt_cache_hit_tokens": 60, "prompt_cache_miss_tokens": 40}
        },
    )

    assert models.token_usage(message) == {
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "total_tokens": 110,
        "prompt_cache_hit_tokens": 60,
        "prompt_cache_miss_tokens": 40,
    }


def test_token_usage_returns_empty_without_usage():
    assert models.token_usage(None) == {}
    assert models.token_usage(AIMessage(content="hi")) == {}


def test_tool_calls_convert_back_to_openai_shape():
    message = AIMessage(
        content="",
        tool_calls=[{"name": "search_knowledge", "args": {"query": "制度"}, "id": "call_1"}],
    )

    assert models.tool_calls_of(message) == [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "search_knowledge", "arguments": '{"query": "制度"}'},
        }
    ]


def test_invalid_tool_calls_keep_raw_arguments_for_retry():
    message = AIMessage(
        content="",
        invalid_tool_calls=[{"name": "web_search", "args": "{bad", "id": "call_2"}],
    )

    calls = models.tool_calls_of(message)

    assert calls[0]["function"]["arguments"] == "{bad"
    assert calls[0]["id"] == "call_2"


def test_text_of_reads_content_blocks():
    message = AIMessage(content=[{"type": "text", "text": "结论"}, {"type": "image"}])

    assert text_of(message) == "结论"


def test_to_messages_survives_invalid_tool_arguments():
    messages = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{bad"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "参数不是合法 JSON"},
    ]

    converted = models.to_messages(messages)

    reply = converted[1]
    assert isinstance(reply, AIMessage)
    assert reply.tool_calls[0]["args"] == {}


def test_stream_adapter_maps_chunks_to_content_events(monkeypatch):
    # 不碰真实网络：用 stub 模型替换工厂，只验证事件映射
    monkeypatch.setattr(models, "chat_model", lambda *args, **kwargs: models.StubChatModel())

    async def collect() -> list[str]:
        return [
            kind
            async for kind, _ in providers.stream_chat_with_tools(
                [{"role": "user", "content": "问题：你好"}],
                [{"type": "function", "function": {"name": "f", "parameters": {}}}],
            )
        ]

    kinds = asyncio.run(collect())

    assert kinds
    assert set(kinds) == {"content"}


def test_deepseek_chunk_keeps_raw_usage_for_cache_stats():
    """依赖私有方法：升级 langchain-openai 后缓存统计会静默丢失，所以钉住。"""
    model = models._DeepSeekChat(model_name="deepseek-chat", api_key=SecretStr("sk-test"))
    chunk = {
        "choices": [],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "prompt_cache_hit_tokens": 8,
        },
    }

    generation = model._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, None)

    assert generation is not None
    assert generation.message.response_metadata["token_usage"]["prompt_cache_hit_tokens"] == 8


def test_deepseek_chunk_without_usage_keeps_metadata_clean():
    model = models._DeepSeekChat(model_name="deepseek-chat", api_key=SecretStr("sk-test"))
    chunk = {"choices": [], "usage": None}

    generation = model._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, None)

    assert generation is not None
    assert "token_usage" not in generation.message.response_metadata


class _FakeToolCallChatModel(BaseChatModel):
    """流式吐出两段工具参数，验证合并与转义，不碰网络。"""

    @property
    def _llm_type(self) -> str:
        return "fake-tool-call"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: object = None,
        **kwargs: object,
    ) -> ChatResult:
        raise NotImplementedError

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: object = None,
        **kwargs: object,
    ):
        parts = [
            {"name": "search_knowledge", "args": '{"query":', "id": "call_1"},
            {"args": '"制度"}'},
        ]
        for part in parts:
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="", tool_call_chunks=[{**part, "index": 0, "type": "tool_call_chunk"}]
                )
            )


def test_stream_adapter_merges_partial_tool_call_chunks(monkeypatch):
    monkeypatch.setattr(models, "chat_model", lambda *args, **kwargs: _FakeToolCallChatModel())

    async def collect() -> list[tuple[str, object]]:
        return [
            (kind, payload)
            async for kind, payload in providers.stream_chat_with_tools(
                [{"role": "user", "content": "q"}]
            )
        ]

    events = asyncio.run(collect())
    calls = next(payload for kind, payload in events if kind == "tool_calls")

    assert calls == [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "search_knowledge", "arguments": '{"query": "制度"}'},
        }
    ]


def test_chat_model_requires_deepseek_key(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    models._build.cache_clear()

    with pytest.raises(ProviderError):
        models.chat_model("deepseek-chat")

    models._build.cache_clear()


def test_error_message_scrubs_api_key(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-secret")

    message = models.error_message(RuntimeError("bad sk-secret"))

    assert "sk-secret" not in message
    assert "***" in message


def test_close_models_clears_cached_instances(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "stub")
    models._build.cache_clear()
    first = models.chat_model("stub-model")

    asyncio.run(models.close_models())

    assert models.chat_model("stub-model") is not first
    models._build.cache_clear()


def test_close_models_closes_underlying_client():
    model = models._DeepSeekChat(model_name="deepseek-chat", api_key=SecretStr("sk-test"))
    client = model.root_async_client
    models._instances.append(model)

    asyncio.run(models.close_models())

    assert client.is_closed()

import asyncio

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from pydantic import SecretStr

from kb import providers
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.common.utils.messages import text_of
from kb.providers import llm


def test_stub_stream_echoes_question_without_usage():
    async def collect() -> str:
        chunks: list[str] = []
        async for chunk in llm.StubChatModel().astream(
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

    assert llm.token_usage(message) == {
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "total_tokens": 110,
        "prompt_cache_hit_tokens": 60,
        "prompt_cache_miss_tokens": 40,
    }


def test_token_usage_returns_empty_without_usage():
    assert llm.token_usage(None) == {}
    assert llm.token_usage(AIMessage(content="hi")) == {}


def test_tool_calls_convert_back_to_openai_shape():
    message = AIMessage(
        content="",
        tool_calls=[{"name": "search_knowledge", "args": {"query": "制度"}, "id": "call_1"}],
    )

    assert llm.tool_calls_of(message) == [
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

    calls = llm.tool_calls_of(message)

    assert calls[0]["function"]["arguments"] == "{bad"
    assert calls[0]["id"] == "call_2"


def test_tool_call_payload_only_trusts_string_id_and_name():
    """非字符串的 id / name 不拼成垃圾，按序号补 id、名字置空。"""
    assert llm._call_payload(None, 123, {}, 3) == {
        "id": "call_3",
        "type": "function",
        "function": {"name": "", "arguments": "{}"},
    }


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

    converted = llm.to_messages(messages)

    reply = converted[1]
    assert isinstance(reply, AIMessage)
    assert reply.tool_calls[0]["args"] == {}


def test_stream_adapter_maps_chunks_to_content_events(monkeypatch):
    # 不碰真实网络：用 stub 模型替换工厂，只验证事件映射
    monkeypatch.setattr(llm, "chat_model", lambda *args, **kwargs: llm.StubChatModel())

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


@pytest.mark.parametrize("reason", ["length", "content_filter"])
def test_stream_adapter_rejects_incomplete_completions(reason):
    class IncompleteChat:
        async def astream(self, *_args, **_kwargs):
            yield AIMessageChunk(content="只有半截的回答")
            yield AIMessageChunk(content="", response_metadata={"finish_reason": reason})

    async def collect() -> None:
        async for _ in llm._stream_chat_completions(
            IncompleteChat(), [{"role": "user", "content": "问题"}], None
        ):
            pass

    with pytest.raises(ProviderError, match="模型回答未生成完整"):
        asyncio.run(collect())


def test_deepseek_chunk_keeps_raw_usage_for_cache_stats():
    """依赖私有方法：升级 langchain-openai 后缓存统计会静默丢失，所以钉住。"""
    model = llm._DeepSeekChat(model_name="deepseek-flash", api_key=SecretStr("sk-test"))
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
    model = llm._DeepSeekChat(model_name="deepseek-flash", api_key=SecretStr("sk-test"))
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
    monkeypatch.setattr(llm, "chat_model", lambda *args, **kwargs: _FakeToolCallChatModel())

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
    llm._build.cache_clear()

    with pytest.raises(ProviderError):
        llm.chat_model("deepseek-flash")

    llm._build.cache_clear()


def test_error_message_scrubs_api_key(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-secret")

    message = llm.error_message(RuntimeError("bad sk-secret"))

    assert "sk-secret" not in message
    assert "***" in message


def test_close_models_refuses_to_rebuild(monkeypatch):
    """退出阶段后台任务仍可能起模型调用：关掉之后不能再建客户端。"""
    monkeypatch.setattr(settings, "llm_provider", "stub")
    monkeypatch.setattr(llm, "_closed", False)
    llm._build.cache_clear()
    llm.chat_model("stub-model")

    asyncio.run(llm.close_models())

    with pytest.raises(ProviderError, match="已关闭"):
        llm.chat_model("stub-model")
    llm._build.cache_clear()


def test_close_models_closes_underlying_client(monkeypatch):
    monkeypatch.setattr(llm, "_closed", False)
    model = llm._DeepSeekChat(model_name="deepseek-flash", api_key=SecretStr("sk-test"))
    client = model.root_async_client
    llm._instances.append(model)

    asyncio.run(llm.close_models())

    assert client.is_closed()


def test_flash_request_keeps_thinking_disabled(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test")
    monkeypatch.setattr(llm, "_instances", [])
    monkeypatch.setattr(llm, "_closed", False)
    llm._build.cache_clear()

    try:
        model = llm.chat_model("deepseek-flash")
        assert isinstance(model, llm._DeepSeekChat)
        payload = model._get_request_payload("你好")
        assert payload["extra_body"] == {"thinking": {"type": "disabled"}}
    finally:
        asyncio.run(llm.close_models())


@pytest.mark.parametrize(
    ("url", "override", "expected"),
    [
        ("https://api.deepseek.com/v1", None, True),
        ("https://proxy.example", None, False),
        ("https://proxy.example", True, True),
        ("https://api.deepseek.com", False, False),
    ],
)
def test_deferred_tools_mode_keeps_chat_completions_gateways_compatible(
    monkeypatch, url, override, expected
):
    monkeypatch.setattr(settings, "llm_base_url", url)
    monkeypatch.setattr(settings, "llm_deferred_tools", override)
    assert llm._uses_responses("deepseek-flash") is expected
    assert llm._uses_responses("deepseek-v4-pro") is False

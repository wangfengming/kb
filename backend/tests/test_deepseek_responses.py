import asyncio
from types import SimpleNamespace

import pytest
from openai.types.responses import ResponseFunctionToolCall, ResponseToolSearchCall

from kb.common.errors import ProviderError
from kb.providers import responses


class _Events:
    def __init__(self, events: list) -> None:
        self.events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    async def __aiter__(self):
        for event in self.events:
            yield event


class _Endpoint:
    def __init__(self, *rounds: list) -> None:
        self.rounds = list(rounds)
        self.requests: list[dict] = []

    async def create(self, **request) -> _Events:
        self.requests.append(request)
        return _Events(self.rounds.pop(0))


def _complete(*items: object, cached: int = 0) -> SimpleNamespace:
    usage = SimpleNamespace(
        input_tokens=500,
        output_tokens=20,
        total_tokens=520,
        input_tokens_details=SimpleNamespace(cached_tokens=cached),
    )
    return SimpleNamespace(
        type="response.completed",
        response=SimpleNamespace(status="completed", output=list(items), usage=usage),
    )


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="response.output_text.delta", delta=text)


def _search(call_id: str, query: str) -> ResponseToolSearchCall:
    return ResponseToolSearchCall(
        id=f"item_{call_id}",
        call_id=call_id,
        type="tool_search_call",
        status="completed",
        execution="client",
        arguments={"query": query},
    )


def _call(name: str = "search_knowledge") -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        call_id="run_tool",
        type="function_call",
        name=name,
        arguments='{"query":"制度"}',
    )


def _spec(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "检索资料",
            "parameters": {"type": "object"},
        },
    }


def _collect(endpoint: _Endpoint, messages: list[dict], specs: list[dict] | None) -> list:
    async def drain() -> list:
        client = SimpleNamespace(responses=endpoint)
        return [
            event
            async for event in responses.stream(client, "deepseek-flash", 0.2, messages, specs)
        ]

    return asyncio.run(drain())


def test_loads_only_requested_authorized_schemas_and_replays_prefix():
    endpoint = _Endpoint(
        [_text("先找工具。"), _complete(_search("one", "search_knowledge web_search"))],
        [_complete(_search("two", "search_knowledge read_document"), cached=256)],
        [_complete(_call(), cached=384)],
        [_text("按资料回答。"), _complete(cached=448)],
    )
    messages = [{"role": "user", "content": "有什么规定？"}]
    specs = [_spec("search_knowledge"), _spec("read_document"), _spec("search_history")]

    events = _collect(endpoint, messages, specs)
    assert ("discard_draft", None) in events
    _, calls = events[-1]
    messages.extend(
        [
            {"role": "assistant", "tool_calls": calls},
            {"role": "tool", "tool_call_id": "run_tool", "content": "制度原文"},
            {"role": "system", "content": "直接回答，禁止再用工具。"},
        ]
    )
    final = _collect(endpoint, messages, None)

    first, discovered, called, last = endpoint.requests
    assert all(request["tools"] == first["tools"] for request in endpoint.requests)
    assert {tool["type"] for tool in first["tools"]} == {"tool_search"}
    assert all(request["tool_choice"] == "auto" for request in endpoint.requests)
    assert discovered["input"][: len(first["input"])] == first["input"]
    assert last["input"][: len(called["input"])] == called["input"]
    loads = [item for item in last["input"] if item.get("type") == "tool_search_output"]
    assert [[tool["name"] for tool in item["tools"]] for item in loads] == [
        ["search_knowledge"],
        ["read_document"],
    ]
    assert last["input"][-2]["type"] == "function_call_output"
    assert final[0] == ("content", "按资料回答。")
    assert final[-1][1]["prompt_cache_hit_tokens"] == 448


def test_final_round_falls_back_without_executing_returned_calls():
    endpoint = _Endpoint(
        [_complete(_search("one", "search_knowledge"))],
        [_complete(_call())],
        [_text("还要查。"), _complete(_call("read_document"))],
        [_text("已有资料不足。"), _complete()],
    )
    messages = [{"role": "user", "content": "查找制度"}]
    _collect(endpoint, messages, [_spec("search_knowledge")])

    final = _collect(endpoint, messages, None)

    assert [kind for kind, _ in final] == ["content", "usage", "discard_draft", "content", "usage"]
    assert [request["tool_choice"] for request in endpoint.requests] == [
        "auto",
        "auto",
        "auto",
        "none",
    ]
    assert endpoint.requests[-1]["input"] == endpoint.requests[-2]["input"]


def test_unknown_tool_search_has_a_finite_budget():
    endpoint = _Endpoint(
        [_complete(_search("one", "web_search"))],
        [_complete(_search("two", "web_search"))],
        [_complete(_search("three", "web_search"))],
        [_text("资料不足。"), _complete()],
    )
    messages = [{"role": "user", "content": "查找制度"}]

    specs = [_spec(name) for name in ("search_knowledge", "read_document", "search_history")]
    final = _collect(endpoint, messages, specs)

    loads = [item["tools"] for item in messages if item.get("type") == "tool_search_output"]
    assert loads == [[], []]
    assert endpoint.requests[-1]["tool_choice"] == "none"
    assert not any(kind == "tool_calls" for kind, _ in final)


def test_stream_disconnection_does_not_dispatch_partial_tool_calls():
    partial = SimpleNamespace(type="response.output_item.done", item=_call())
    endpoint = _Endpoint([partial])

    with pytest.raises(ProviderError, match="完成前断开"):
        _collect(endpoint, [{"role": "user", "content": "查找制度"}], [_spec("search_knowledge")])


def test_replays_tool_error_without_resending_malformed_arguments():
    endpoint = _Endpoint([_complete()])
    messages = [
        {"role": "user", "content": "查找制度"},
        {
            "role": "assistant",
            "tool_calls": [responses._call_payload(_call(), {"search_knowledge"})],
        },
        {"role": "tool", "tool_call_id": "run_tool", "content": "参数不是合法 JSON"},
    ]
    messages[1]["tool_calls"][0]["function"]["arguments"] = "{"

    _collect(endpoint, messages, None)

    sent = endpoint.requests[0]["input"]
    assert sent[1]["arguments"] == "{}"
    assert sent[1]["call_id"] == sent[2]["call_id"] == "run_tool"
    assert sent[2]["output"] == "参数不是合法 JSON"


def test_same_response_cannot_use_a_schema_it_is_still_requesting():
    endpoint = _Endpoint([_complete(_search("one", "search_knowledge"), _call())])
    messages = [{"role": "user", "content": "查找制度"}]
    events = _collect(endpoint, messages, [_spec("search_knowledge")])

    assert events[-1][0] == "tool_calls"
    assert events[-1][1][0]["schema_loaded"] is False
    assert messages[-1]["tools"][0]["name"] == "search_knowledge"


def test_incomplete_stream_preserves_usage_and_fails_instead_of_finishing():
    terminal = _complete(_call(), cached=256)
    terminal.type = "response.incomplete"
    terminal.response.status = "incomplete"
    endpoint = _Endpoint([_text("半截回答"), terminal])

    async def drain() -> None:
        client = SimpleNamespace(responses=endpoint)
        messages = [{"role": "user", "content": "查找制度"}]
        captured = []
        with pytest.raises(ProviderError, match="未生成完整"):
            async for event in responses.stream(client, "deepseek-flash", 0.2, messages, None):
                captured.append(event)
        assert [kind for kind, _ in captured] == ["content", "usage"]
        assert captured[-1][1]["prompt_cache_miss_tokens"] == 244

    asyncio.run(drain())


def test_discovery_batch_cannot_exceed_remaining_limit():
    endpoint = _Endpoint(
        [_complete(*[_search(str(i), "search_knowledge") for i in range(3)])],
        [_text("资料不足。"), _complete()],
    )
    messages = [{"role": "user", "content": "查找制度"}]

    _collect(endpoint, messages, [_spec("search_knowledge")])

    assert not any(item.get("type") == "tool_search_output" for item in messages)
    assert endpoint.requests[-1]["tool_choice"] == "none"


def test_reports_cached_and_uncached_input_separately_to_langfuse(monkeypatch):
    updates = []
    span = SimpleNamespace(update=lambda **data: updates.append(data), close=lambda: None)
    monkeypatch.setattr(responses.observability, "open_span", lambda *_a, **_kw: span)
    endpoint = _Endpoint([_text("回答"), _complete(cached=256)])

    _collect(endpoint, [{"role": "user", "content": "查找制度"}], None)

    assert updates[-1]["usage_details"] == {
        "input": 244,
        "input_cache_read": 256,
        "output": 20,
        "total": 520,
    }

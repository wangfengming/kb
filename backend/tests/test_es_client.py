"""ES 请求的重试口径：连接层错误重试一次，超时与 4xx 不重试。"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import pytest

from kb.common import es


def _run(
    handler: Callable[[httpx.Request], httpx.Response],
    action: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]],
) -> httpx.Response:
    """用 MockTransport 跑一次请求，不连真实 ES。"""

    async def run() -> httpx.Response:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://es")
        try:
            return await action(client)
        finally:
            await client.aclose()

    return asyncio.run(run())


def test_request_retries_once_after_connection_error():
    """ES 重启后池里可能是死连接，换一条重发就该成功。"""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("Server disconnected")
        return httpx.Response(200, json={"ok": True})

    resp = _run(
        handler,
        lambda client: es.request(client, "POST", "/kb_chunks/_search", json={}),
    )

    assert resp.status_code == 200
    assert len(calls) == 2


def test_request_raises_when_retry_also_fails():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("connection refused")

    with pytest.raises(httpx.ConnectError):
        _run(handler, lambda client: es.request(client, "POST", "/kb_chunks/_search"))

    assert len(calls) == 2


def test_request_sends_once_when_first_try_succeeds():
    """重试只发生在失败之后，成功路径不能多打一次（bulk 会被重复写）。"""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"ok": True})

    resp = _run(handler, lambda client: es.request(client, "POST", "/kb_chunks/_bulk"))

    assert resp.status_code == 200
    assert len(calls) == 1


def test_ensure_index_tolerates_concurrent_creation():
    """API 与 worker 同时启动时，后到者收到的 400 不能变成启动失败。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(404)
        return httpx.Response(400, json={"error": {"type": "resource_already_exists_exception"}})

    async def run() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://es")
        try:
            await es.ensure_index(client, "kb_test", {})
        finally:
            await client.aclose()

    asyncio.run(run())


def test_request_does_not_retry_timeout():
    """超时重试会把一轮问答的等待翻倍，必须只失败一次。"""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("read timed out")

    with pytest.raises(httpx.ReadTimeout):
        _run(handler, lambda client: es.request(client, "POST", "/kb_chunks/_search"))

    assert len(calls) == 1


def test_request_does_not_retry_client_error():
    """404 这类业务错误重试没有意义，直接交给调用方处理。"""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    resp = _run(
        handler,
        lambda client: es.request(client, "POST", "/kb_chunks/_delete_by_query"),
    )

    assert resp.status_code == 404
    assert len(calls) == 1


def test_close_stops_client_recreation(monkeypatch):
    """退出阶段后台任务仍可能查 ES：关掉之后不能再建客户端。"""
    closed: list[bool] = []

    class _FakeClient:
        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(es, "_client", _FakeClient())
    monkeypatch.setattr(es, "_closed", False)

    asyncio.run(es.close())

    assert closed == [True]
    with pytest.raises(RuntimeError, match="已关闭"):
        asyncio.run(es.get_client())

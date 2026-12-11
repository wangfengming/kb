import asyncio

import httpx
import pytest

from kb.chat import urltool


def test_extract_url_strips_trailing_punctuation():
    assert (
        urltool.extract_url("看下 https://example.com/a?b=1。 谢谢") == "https://example.com/a?b=1"
    )
    assert urltool.extract_url("没有链接") is None


def test_extract_url_keeps_balanced_parentheses():
    url = "https://zh.wikipedia.org/wiki/Foo_(bar)"
    assert urltool.extract_url(f"见 {url}") == url
    assert urltool.extract_url("[链接](https://example.com/x)") == "https://example.com/x"
    assert urltool.extract_url("看下 https://example.com/a）。") == "https://example.com/a"


def test_html_text_drops_script_and_keeps_blocks():
    html = "<div>Hello<script>alert(1)</script><p>世界</p><style>.a{}</style></div>"
    text = urltool._html_text(html)
    assert "Hello" in text
    assert "世界" in text
    assert "alert" not in text
    assert ".a{}" not in text


def test_html_text_unescapes_entities():
    assert urltool._html_text("<p>a &amp; b</p>") == "a & b"


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "localhost",
        "10.0.0.8",
        "192.168.1.2",
        "169.254.169.254",
        "::1",
        "100.64.0.1",
        "224.0.0.1",
    ],
)
def test_private_hosts_are_rejected(host):
    # 这个接口能让服务端发起任意请求，内网地址必须挡住
    with pytest.raises(urltool.FetchError):
        urltool._check_host(host)


def test_fetch_page_rejects_non_http_scheme():
    with pytest.raises(urltool.FetchError):
        asyncio.run(urltool.fetch_page("file:///etc/passwd"))


def test_fetch_page_rejects_redirect_to_private_host(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:9200/"})

    async def run() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(urltool.providers, "client", lambda: client)

        def check(host: str) -> None:
            if host == "127.0.0.1":
                raise urltool.FetchError("内网地址")

        monkeypatch.setattr(urltool, "_check_host", check)
        try:
            with pytest.raises(urltool.FetchError):
                await urltool.fetch_page("https://example.com/a")
        finally:
            await client.aclose()

    asyncio.run(run())
    assert calls == ["https://example.com/a"]


def test_fetch_page_follows_public_redirect(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(302, headers={"location": "/b"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"hello")

    async def run() -> tuple[str, str]:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(urltool.providers, "client", lambda: client)
        monkeypatch.setattr(urltool, "_check_host", lambda host: None)
        try:
            return await urltool.fetch_page("https://example.com/a")
        finally:
            await client.aclose()

    assert asyncio.run(run()) == ("https://example.com/b", "hello")
    assert calls == ["https://example.com/a", "https://example.com/b"]


def test_fetch_page_stops_after_too_many_redirects(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "/loop"})

    async def run() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(urltool.providers, "client", lambda: client)
        monkeypatch.setattr(urltool, "_check_host", lambda host: None)
        try:
            with pytest.raises(urltool.FetchError, match="重定向次数过多"):
                await urltool.fetch_page("https://example.com/loop")
        finally:
            await client.aclose()

    asyncio.run(run())
    assert len(calls) == urltool.MAX_REDIRECTS + 1


@pytest.mark.parametrize(
    "url",
    ["http://example.com:8080/a", "http://user:pass@example.com/a"],
)
def test_fetch_page_rejects_nonstandard_port_and_userinfo(monkeypatch, url):
    monkeypatch.setattr(urltool, "_check_host", lambda host: None)

    with pytest.raises(urltool.FetchError):
        asyncio.run(urltool.fetch_page(url))

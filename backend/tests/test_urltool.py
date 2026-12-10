import asyncio

import pytest

from kb.common.service import urltool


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


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "10.0.0.8", "192.168.1.2"])
def test_private_hosts_are_rejected(host):
    # 这个接口能让服务端发起任意请求，内网地址必须挡住
    with pytest.raises(urltool.FetchError):
        urltool._check_host(host)


def test_fetch_page_rejects_non_http_scheme():
    with pytest.raises(urltool.FetchError):
        asyncio.run(urltool.fetch_page("file:///etc/passwd"))

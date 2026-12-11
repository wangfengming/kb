"""抓取用户提到的网页，转成纯文本段落。

只用于"看看这个链接"这类明确给了 URL 的请求，不做站内爬取。
"""

from __future__ import annotations

import ipaddress
import re
import socket
from html import unescape
from urllib.parse import urlparse

import httpx

from kb import observability, providers

MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 12000
TIMEOUT = 15.0

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.I)
_BLOCKED = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "::1/128",
    "fc00::/7",
)
PRIVATE_NETS = [ipaddress.ip_network(net) for net in _BLOCKED]

_DROP_BLOCKS = re.compile(r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>", re.I | re.S)
_BLOCK_TAGS = re.compile(r"</?(p|div|br|li|tr|h[1-6]|section|article|header|footer)[^>]*>", re.I)
_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t\u00a0]+")
_TRAILING = ".,;，。；"
_CLOSING = {")": "(", "）": "（", "]": "["}


class FetchError(providers.ProviderError):
    """抓取失败，消息可直接展示给用户。"""


def extract_url(text: str) -> str | None:
    """取消息里的第一个链接。"""
    match = URL_PATTERN.search(text)
    return _trim_url(match.group(0)) if match else None


def _trim_url(url: str) -> str:
    """去掉尾部句读；右括号在 URL 内成对时保留（维基百科这类路径本身带括号）。"""
    while url:
        last = url[-1]
        if last in _TRAILING:
            url = url[:-1]
            continue
        opener = _CLOSING.get(last)
        if opener and url.count(opener) < url.count(last):
            url = url[:-1]
            continue
        break
    return url


def _check_host(hostname: str) -> None:
    """拒绝内网地址：这个接口能让服务端发起任意请求，必须挡住 SSRF。"""
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError as exc:
        raise FetchError(f"无法解析域名：{hostname}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address.is_private or address.is_loopback or address.is_link_local:
            raise FetchError("出于安全考虑，不能读取内网地址")
        if any(address in net for net in PRIVATE_NETS):
            raise FetchError("出于安全考虑，不能读取内网地址")


@observability.observed("url.fetch", capture_input=False)
async def fetch_page(url: str) -> tuple[str, str]:
    """返回 (标题, 正文)，正文已截断到 MAX_CHARS。"""
    observability.set_input({"url": url})
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise FetchError("只支持 http/https 链接")
    _check_host(parsed.hostname)

    try:
        async with providers.client().stream(
            "GET", url, timeout=TIMEOUT, follow_redirects=True, headers=_headers()
        ) as response:
            if response.status_code >= 400:
                raise FetchError(f"网页返回 {response.status_code}")
            content_type = response.headers.get("content-type", "")
            raw = await _read_limited(response)
            # 编码要在响应上下文内取，流式读取后拿不到 content
            encoding = response.encoding or "utf-8"
    except httpx.TimeoutException as exc:
        raise FetchError("网页响应超时，站点可能较慢或不可达") from exc
    except httpx.ConnectError as exc:
        raise FetchError(f"无法连接该网站：{parsed.hostname}") from exc
    except httpx.HTTPError as exc:
        raise FetchError(f"网页打开失败：{type(exc).__name__}") from exc

    body = raw.decode(encoding, errors="ignore")
    if "html" not in content_type and "xml" not in content_type:
        return url, body[:MAX_CHARS]
    return _html_title(body) or url, _html_text(body)


def _headers() -> dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (compatible; kb-reader/1.0)",
        "Accept": "text/html,application/xhtml+xml",
    }


async def _read_limited(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_BYTES:
            raise FetchError("网页内容超过 2MB，暂不支持")
        chunks.append(chunk)
    return b"".join(chunks)


def _html_title(html: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return unescape(_SPACES.sub(" ", match.group(1)).strip())[:200] if match else ""


def _html_text(html: str) -> str:
    """去脚本样式、块级标签转换行、剥标签；够用即可，不引入解析库。"""
    text = _DROP_BLOCKS.sub("\n", html)
    text = _BLOCK_TAGS.sub("\n", text)
    text = _TAGS.sub("", text)
    text = unescape(text)
    lines = [_SPACES.sub(" ", line).strip() for line in text.splitlines()]
    kept = [line for line in lines if line]
    return "\n".join(kept)[:MAX_CHARS]

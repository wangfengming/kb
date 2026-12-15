"""抓取用户提到的网页，转成纯文本段落。

只用于"看看这个链接"这类明确给了 URL 的请求，不做站内爬取。
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from html import unescape
from urllib.parse import urljoin, urlparse

import httpx

from kb import providers
from kb.common import observability
from kb.providers.http import client

MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 12000
TIMEOUT = 15.0
# 一次读取链接最多跟 3 次重定向，总耗时不超过 30s；每跳都要重新校验目标。
MAX_REDIRECTS = 3
TOTAL_TIMEOUT = 30.0
ALLOWED_PORTS = (None, 80, 443)

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.I)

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
    except (OSError, UnicodeError) as exc:
        raise FetchError(f"无法解析域名：{hostname}") from exc
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError as exc:
            raise FetchError("域名解析结果不是合法地址") from exc
        # is_global 覆盖私有、回环、链路本地、保留、未指定与 CGNAT；多播要单独挡。
        if not address.is_global or address.is_multicast:
            raise FetchError("出于安全考虑，不能读取内网地址")


async def _validate_url(url: str) -> str:
    """校验单跳目标；重定向后的每一跳都要重新走这里。"""
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise FetchError("链接格式不合法") from exc
    # hostname 是可空属性，先取成局部变量，判空之后当 str 用
    hostname = parsed.hostname
    if parsed.scheme not in {"http", "https"} or not hostname:
        raise FetchError("只支持 http/https 链接")
    if parsed.username or parsed.password:
        raise FetchError("链接不能包含用户名或密码")
    try:
        port = parsed.port
    except ValueError as exc:
        raise FetchError("链接端口不合法") from exc
    if port not in ALLOWED_PORTS:
        raise FetchError("只支持 80/443 端口")
    # getaddrinfo 是阻塞系统调用，不能直接跑在事件循环里
    await asyncio.to_thread(_check_host, hostname)
    return hostname


@observability.observed("url.fetch", capture_input=False)
async def fetch_page(url: str) -> tuple[str, str]:
    """返回 (标题, 正文)，正文已截断到 MAX_CHARS。"""
    observability.set_input({"url": url})
    current, body, content_type = await _read_page(url)
    if "html" not in content_type and "xml" not in content_type:
        return current, body[:MAX_CHARS]
    body_text: str = await asyncio.to_thread(_html_text, body)
    return _html_title(body) or current, body_text


async def _read_page(url: str) -> tuple[str, str, str]:
    """手动逐跳跟随重定向，返回 (最终 URL, 正文, Content-Type)。"""
    current = url
    deadline = time.monotonic() + TOTAL_TIMEOUT

    # httpx 自动跟随重定向时只校验了初始 host，302 到 127.0.0.1 就能绕过 SSRF 防护。
    # 这里手动逐跳跟随，每一跳都重新校验 host、协议与端口。
    for _ in range(MAX_REDIRECTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("网页读取超时")
        result = await _request(current, remaining)
        if isinstance(result, str):
            current = result
            continue
        return result
    raise FetchError("重定向次数过多")


async def _request(url: str, remaining: float) -> str | tuple[str, str, str]:
    """单跳请求；重定向返回新 URL，正常响应返回 (URL, 正文, Content-Type)。"""
    try:
        hostname = await asyncio.wait_for(_validate_url(url), timeout=remaining)
    except TimeoutError as exc:
        raise FetchError("网页读取超时") from exc
    try:
        async with client().stream(
            "GET",
            url,
            timeout=min(TIMEOUT, remaining),
            follow_redirects=False,
            headers=_headers(),
        ) as response:
            if response.is_redirect:
                return _next_url(url, response)
            if response.status_code >= 400:
                raise FetchError(f"网页返回 {response.status_code}")
            content_type = response.headers.get("content-type", "")
            raw = await _read_limited(response)
            # 编码要在响应上下文内取，流式读取后拿不到 content
            encoding = response.encoding or "utf-8"
            return url, raw.decode(encoding, errors="ignore"), content_type
    except httpx.TimeoutException as exc:
        raise FetchError("网页响应超时，站点可能较慢或不可达") from exc
    except httpx.ConnectError as exc:
        raise FetchError(f"无法连接该网站：{hostname}") from exc
    except httpx.InvalidURL as exc:
        raise FetchError("链接格式不合法") from exc
    except httpx.HTTPError as exc:
        raise FetchError(f"网页打开失败：{type(exc).__name__}") from exc


def _next_url(current: str, response: httpx.Response) -> str:
    location = response.headers.get("location")
    if not location:
        raise FetchError("重定向缺少 Location")
    return urljoin(current, location)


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

"""联网搜索：DeepSeek 搜索接口与域名白名单。"""

from __future__ import annotations

from urllib.parse import urlparse

from kb.common import observability
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.providers.http import _post_json


@observability.observed("web.search", as_type="retriever", capture_input=False)
async def web_search(query: str, count: int = 5) -> list[dict]:
    observability.set_input({"query": query, "count": count})
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY，无法联网")
    url = f"{settings.llm_base_url}/v1/tools/search"
    headers = {"Authorization": f"Bearer {settings.deepseek_api_key}"}
    body = {"query": query, "count": count, "need_content": True}
    data = await _post_json(url, body, headers, what="联网搜索")
    items = data.get("results") or data.get("data") or []
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("link") or ""
        if not _domain_allowed(url):
            continue
        out.append(
            {
                "title": item.get("title") or item.get("name") or "",
                "url": url,
                "snippet": _snippet(item),
            }
        )
    return out


def _snippet(item: dict) -> str:
    """DeepSeek 搜索返回的是 summary，其它实现可能是 content / snippet。"""
    for key in ("content", "summary", "snippet"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value[:1200]
    return ""


def _domain_allowed(url: str) -> bool:
    """白名单为空表示不限制；配置了就只保留命中域名的结果。"""
    allowed = settings.web_search_allowed_domains.strip()
    if not allowed:
        return True
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    return any(
        host == domain or host.endswith("." + domain)
        for domain in (part.strip().lower() for part in allowed.split(",") if part.strip())
    )

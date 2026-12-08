"""外部模型接入：embedding / rerank / chat / 联网搜索。

设计约定：
- 所有 provider 都有 stub 实现，未配置 KEY 时也能跑通全链路（仅本地调试）。
- 调用失败抛 ProviderError，消息可直接给用户看。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import httpx

from kb.common.config import settings

# 百炼 embedding 单请求上限，批大小不能超过它
EMBED_BATCH = 10


class ProviderError(Exception):
    """外部服务不可用，消息面向用户。"""


_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10))
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def stub_ready() -> bool:
    return settings.embedding_provider == "stub" or settings.llm_provider == "stub"


# ---------------------------------------------------------------- embedding


async def embed(texts: list[str], text_type: str) -> list[list[float]]:
    """text_type: query | document，百炼要求区分，混用会拉低召回。"""
    if not texts:
        return []
    if settings.embedding_provider == "stub":
        return [_stub_vector(text) for text in texts]
    return await _bailian_embed(texts, text_type)


async def _bailian_embed(texts: list[str], text_type: str) -> list[list[float]]:
    if not settings.dashscope_api_key:
        raise ProviderError("未配置 DASHSCOPE_API_KEY")
    url = f"{settings.dashscope_base_url}/api/v1/services/embeddings/text-embedding/text-embedding"
    headers = {"Authorization": f"Bearer {settings.dashscope_api_key}"}
    out: list[list[float]] = []

    for start in range(0, len(texts), EMBED_BATCH):
        batch = texts[start : start + EMBED_BATCH]
        body = {
            "model": settings.embedding_model,
            "input": {"texts": batch},
            "parameters": {"text_type": text_type, "dimension": settings.embedding_dim},
        }
        data = await _post_json(url, body, headers, what="embedding")
        items = sorted(data["output"]["embeddings"], key=lambda x: x["text_index"])
        if len(items) != len(batch):
            raise ProviderError("embedding 返回条数与请求不一致")
        out.extend(item["embedding"] for item in items)

    return [_normalize(v) for v in out]


def _stub_vector(text: str) -> list[float]:
    """本地调试用：字符 bigram 哈希投影，有词面相似性，不花钱。"""
    dim = settings.embedding_dim
    vec = [0.0] * dim
    grams = [text[i : i + 2] for i in range(max(len(text) - 1, 1))]
    for gram in grams:
        h = int.from_bytes(hashlib.blake2b(gram.encode(), digest_size=8).digest(), "big")
        vec[h % dim] += 1.0 if (h >> 63) & 1 else -1.0
    return _normalize(vec)


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


# ---------------------------------------------------------------- rerank


async def rerank(query: str, docs: list[str], top_n: int) -> list[tuple[int, float]]:
    """返回 (原始下标, 分数)，按分数降序。"""
    if not docs:
        return []
    if settings.rerank_provider == "stub":
        return _stub_rerank(query, docs, top_n)
    return await _bailian_rerank(query, docs, top_n)


async def _bailian_rerank(query: str, docs: list[str], top_n: int) -> list[tuple[int, float]]:
    if not settings.dashscope_api_key:
        raise ProviderError("未配置 DASHSCOPE_API_KEY")
    url = f"{settings.dashscope_base_url}/api/v1/services/rerank/text-rerank/text-rerank"
    headers = {"Authorization": f"Bearer {settings.dashscope_api_key}"}
    body = {
        "model": settings.rerank_model,
        "input": {"query": query, "documents": docs},
        "parameters": {"top_n": min(top_n, len(docs)), "return_documents": False},
    }
    data = await _post_json(url, body, headers, what="rerank")
    results = data["output"]["results"]
    return [(int(r["index"]), float(r["relevance_score"])) for r in results]


def _stub_rerank(query: str, docs: list[str], top_n: int) -> list[tuple[int, float]]:
    def score(text: str) -> float:
        q = set(_grams(query))
        if not q:
            return 0.0
        return len(q & set(_grams(text))) / len(q)

    ranked = sorted(((i, score(d)) for i, d in enumerate(docs)), key=lambda x: -x[1])
    return ranked[:top_n]


def _grams(text: str) -> list[str]:
    return [text[i : i + 2] for i in range(max(len(text) - 1, 1))]


# ---------------------------------------------------------------- chat


async def stream_chat(
    messages: list[dict], model: str | None = None
) -> AsyncIterator[tuple[str, str]]:
    """产出 (channel, text)：channel 为 content 或 reasoning。

    推理内容来自推理模型（如 deepseek-reasoner）的 reasoning_content，
    普通模型不返回，channel 就只有 content。
    """
    if settings.llm_provider == "stub":
        async for piece in _stub_stream(messages):
            yield ("content", piece)
        return
    async for item in _deepseek_stream(messages, model or settings.llm_model):
        yield item


async def stream_chat_with_tools(
    messages: list[dict],
    tools: list[dict] | None = None,
    model: str | None = None,
) -> AsyncIterator[tuple[str, object]]:
    """流式调用模型并按事件产出：

    - ("reasoning", str)：推理内容（仅推理模型）
    - ("content", str)：正文增量
    - ("tool_calls", list)：本轮要调用的工具（流结束后一次性给出）

    传 tools=None 时模型只能回答，不能再调工具，用于强制收敛。
    """
    if settings.llm_provider == "stub":
        async for piece in _stub_stream(messages):
            yield ("content", piece)
        return
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY")

    url = f"{settings.llm_base_url}/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.deepseek_api_key}"}
    body: dict = {
        "model": model or settings.llm_model,
        "messages": messages,
        "stream": True,
        "temperature": 0.2,
    }
    if tools:
        body["tools"] = tools

    partial: dict[int, dict] = {}
    async with client().stream("POST", url, json=body, headers=headers) as resp:
        if resp.status_code >= 400:
            detail = (await resp.aread()).decode(errors="ignore")[:300]
            raise ProviderError(f"模型服务错误 {resp.status_code}: {detail}")
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            delta = _delta_of(payload)
            if delta is None:
                continue
            if delta.get("reasoning_content"):
                yield ("reasoning", delta["reasoning_content"])
            if delta.get("content"):
                yield ("content", delta["content"])
            for chunk in delta.get("tool_calls") or []:
                _merge_tool_call(partial, chunk)

    if partial:
        yield ("tool_calls", [partial[index] for index in sorted(partial)])


def _delta_of(payload: str) -> dict | None:
    try:
        return json.loads(payload)["choices"][0]["delta"]
    except (KeyError, IndexError, json.JSONDecodeError):
        return None


def _merge_tool_call(partial: dict[int, dict], chunk: dict) -> None:
    """流式下 name 只来一次，arguments 分片到达，按 index 累积。"""
    index = int(chunk.get("index", 0))
    slot = partial.setdefault(
        index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
    )
    if chunk.get("id"):
        slot["id"] = chunk["id"]
    function = chunk.get("function") or {}
    if function.get("name"):
        slot["function"]["name"] = function["name"]
    if function.get("arguments"):
        slot["function"]["arguments"] += function["arguments"]


async def _deepseek_stream(messages: list[dict], model: str) -> AsyncIterator[tuple[str, str]]:
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY")
    url = f"{settings.llm_base_url}/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.deepseek_api_key}"}
    body = {"model": model, "messages": messages, "stream": True, "temperature": 0.2}

    async with client().stream("POST", url, json=body, headers=headers) as resp:
        if resp.status_code >= 400:
            detail = (await resp.aread()).decode(errors="ignore")[:300]
            raise ProviderError(f"模型服务错误 {resp.status_code}: {detail}")
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                delta = json.loads(payload)["choices"][0]["delta"]
            except (KeyError, IndexError, json.JSONDecodeError):
                continue
            reasoning = delta.get("reasoning_content")
            if reasoning:
                yield ("reasoning", reasoning)
            content = delta.get("content")
            if content:
                yield ("content", content)


async def _stub_stream(messages: list[dict]) -> AsyncIterator[str]:
    raw = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    question = raw.rsplit("问题：", 1)[-1] if "问题：" in raw else raw
    text = (
        "【stub 模型】本地链路已通，检索结果见右侧引用。\n\n"
        f"收到问题：{question}\n\n"
        "配置 DEEPSEEK_API_KEY 并将 LLM_PROVIDER 设为 deepseek 后，由真实模型作答。"
    )
    for i in range(0, len(text), 12):
        await asyncio.sleep(0.01)
        yield text[i : i + 12]


async def complete_json(prompt: str, model: str | None = None, max_tokens: int = 64) -> dict:
    """单轮 JSON 补全；分类只输出几个字段，记忆抽取需要更大的上限。"""
    if settings.llm_provider == "stub":
        return {}
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY")
    url = f"{settings.llm_base_url}/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.deepseek_api_key}"}
    body = {
        "model": model or settings.llm_classifier_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    data = await _post_json(url, body, headers, what="分类模型")
    content = data["choices"][0]["message"]["content"]
    content = re.sub(r"^\s*```(json)?|\s*```\s*$", "", content.strip())
    return json.loads(content)


async def complete_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
    """单轮纯文本补全，用于改写这类不需要 JSON 的短任务。"""
    if settings.llm_provider == "stub":
        return ""
    if not settings.deepseek_api_key:
        raise ProviderError("未配置 DEEPSEEK_API_KEY")
    url = f"{settings.llm_base_url}/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.deepseek_api_key}"}
    body = {
        "model": model or settings.llm_classifier_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    data = await _post_json(url, body, headers, what="改写模型")
    return str(data["choices"][0]["message"]["content"] or "").strip()


# ---------------------------------------------------------------- web search


async def web_search(query: str, count: int = 5) -> list[dict]:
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
    return any(host == domain or host.endswith("." + domain)
               for domain in (part.strip().lower() for part in allowed.split(",") if part.strip()))


# ---------------------------------------------------------------- http


async def _post_json(url: str, body: dict, headers: dict, what: str) -> dict:
    last: Exception | None = None
    for attempt in range(3):
        try:
            resp = await client().post(url, json=body, headers=headers)
            if resp.status_code >= 500:
                raise ProviderError(f"{what}服务 {resp.status_code}")
            if resp.status_code >= 400:
                detail = resp.text[:300]
                raise ProviderError(f"{what}调用失败 {resp.status_code}: {detail}")
            return resp.json()
        except (httpx.HTTPError, ProviderError) as exc:
            last = exc
            if isinstance(exc, ProviderError) and "调用失败" in str(exc):
                raise
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
    raise ProviderError(f"{what}请求失败：{last}")


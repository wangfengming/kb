"""外部模型接入：embedding / rerank / 联网搜索，以及对话模型的流式事件适配。

设计约定：
- 对话模型统一走 `kb.models` 的工厂（LangChain `ChatDeepSeek`），这里只做事件映射。
- embedding / rerank / 联网搜索仍是各自的原生 HTTP 接口，LangChain 没有等价能力。
- 所有 provider 都可 stub，未配置 KEY 时也能跑通全链路（仅本地调试）。
- 调用失败抛 ProviderError，消息可直接给用户看。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from collections.abc import AsyncIterator, Iterator
from functools import partial
from urllib.parse import urlparse

import httpx
from langchain_core.messages import AIMessageChunk, BaseMessage

from kb import models, observability
from kb.common.cache import TTLCache
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.common.singleflight import SingleFlight
from kb.common.utils.messages import text_of

# 百炼 embedding 单请求上限，批大小不能超过它
EMBED_BATCH = 10
# 正常外部调用远低于这个值；只有明显变慢才单独记录，避免日志被刷屏
SLOW_CALL_MS = 800
# 失败重试的退避基数；测试里改成 0，避免用例真的睡
RETRY_BASE_DELAY_S = 0.5

log = logging.getLogger(__name__)

_client: httpx.AsyncClient | None = None

# 同一 query 在记忆召回、检索工具、重复提问之间复用；key 只存哈希，不存原文
_QUERY_CACHE: TTLCache[tuple[float, ...]] = TTLCache(
    settings.embed_cache_ttl_s, max_items=settings.embed_cache_max_items
)
_QUERY_FLIGHT = SingleFlight(_QUERY_CACHE)


def reset_embed_cache() -> None:
    """清空 query 向量缓存与在途表；测试与手动排查用。"""
    _QUERY_FLIGHT.clear()


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=10),
            # httpx 默认的 keep-alive 很短：检索空闲一两分钟后，下一条 query 要重新
            # 建连（DNS + TCP + TLS）；解析抖动或网络慢时会把首条检索拖到 1s 以上。
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=300,
            ),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# ---------------------------------------------------------------- embedding


@observability.observed("embedding", as_type="embedding", capture_input=False, capture_output=False)
async def embed(texts: list[str], text_type: str) -> list[list[float]]:
    """text_type: query | document，百炼要求区分，混用会拉低召回。"""
    observability.set_input({"count": len(texts), "text_type": text_type})
    if not texts:
        return []
    if settings.embedding_provider == "stub":
        return [_stub_vector(text) for text in texts]
    return await _bailian_embed(texts, text_type)


async def embed_query(text: str) -> list[float]:
    """取单条 query 向量；同文本走进程内缓存，并发未命中合并成一次请求。"""
    normalized = text.strip()
    if settings.embed_cache_ttl_s <= 0:
        return (await embed([normalized], "query"))[0]
    vector = await _QUERY_FLIGHT.run(
        _query_key(normalized), partial(_embed_query_value, normalized), label="query 向量"
    )
    # 缓存里是 tuple；返回副本，避免调用方原地修改共享值
    return list(vector)


async def _embed_query_value(text: str) -> tuple[float, ...]:
    return tuple((await embed([text], "query"))[0])


def _query_key(text: str) -> str:
    """key 含 provider / 模型 / 维度，换配置不会读到旧向量；原文只保留哈希。"""
    digest = hashlib.sha256(text.encode()).hexdigest()
    return (
        f"{settings.embedding_provider}:{settings.embedding_model}:"
        f"{settings.embedding_dim}:query:{digest}"
    )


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


@observability.observed("rerank", capture_input=False)
async def rerank(query: str, docs: list[str], top_n: int) -> list[tuple[int, float]]:
    """返回 (原始下标, 分数)，按分数降序。"""
    observability.set_input({"query": query[:200], "docs": len(docs), "top_n": top_n})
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


async def stream_chat_with_tools(
    messages: list[dict],
    tools: list[dict] | None = None,
    model: str | None = None,
    temperature: float | None = None,
) -> AsyncIterator[tuple[str, object]]:
    """流式调用模型并产出事件：reasoning / content / tool_calls / usage。

    tools=None 时模型只能回答，不能再调工具，用于强制收敛。
    temperature 显式传入时覆盖全局生成温度；评测传 0 保证重复跑可比。
    """
    chat = models.chat_model(
        model or settings.llm_model,
        temperature=settings.llm_temperature if temperature is None else temperature,
        timeout=settings.llm_request_timeout_s,
    )
    bound = chat.bind_tools(tools) if tools else chat
    accumulated: AIMessageChunk | None = None

    try:
        async for chunk in bound.astream(
            models.to_messages(messages), config=observability.langchain_config()
        ):
            if isinstance(chunk, AIMessageChunk):
                accumulated = chunk if accumulated is None else accumulated + chunk
            for event in _chunk_events(chunk):
                yield event
    except Exception as exc:  # noqa: BLE001 - 统一转成可展示的 ProviderError
        raise ProviderError(models.error_message(exc)) from exc

    calls = models.tool_calls_of(accumulated) if accumulated is not None else []
    if calls:
        yield ("tool_calls", calls)


def _chunk_events(chunk: BaseMessage) -> Iterator[tuple[str, object]]:
    """一条流式分片 → 零到多条事件；正文与推理分开，用量单独透出。"""
    reasoning = chunk.additional_kwargs.get("reasoning_content")
    if reasoning:
        yield ("reasoning", str(reasoning))
    text = text_of(chunk)
    if text:
        yield ("content", text)
    usage = models.token_usage(chunk)
    if usage:
        yield ("usage", usage)


async def complete_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
    """单轮纯文本补全，用于会话摘要这类不需要 JSON 的短任务。"""
    if settings.llm_provider == "stub":
        return ""
    chat = models.chat_model(
        model or settings.llm_classifier_model,
        temperature=0,
        max_tokens=max_tokens,
        timeout=settings.llm_request_timeout_s,
        max_retries=1,
    )
    try:
        message = await chat.ainvoke(prompt, config=observability.langchain_config())
    except Exception as exc:  # noqa: BLE001 - 统一转成可展示的 ProviderError
        raise ProviderError(models.error_message(exc)) from exc
    return text_of(message).strip()


# ---------------------------------------------------------------- web search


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


# ---------------------------------------------------------------- http


async def _post_json(url: str, body: dict, headers: dict, what: str) -> dict:
    """POST 一次并解析 JSON；只重试「换时间再试会好」的失败。

    429 与 5xx/网络错误重试，4xx（KEY 错、参数错）直接抛，避免把永久错误
    重试三遍；429 优先按供应商给的 Retry-After 退避。
    """
    last: Exception | None = None
    for attempt in range(3):
        started = time.perf_counter()
        try:
            resp = await client().post(url, json=body, headers=headers)
            elapsed = (time.perf_counter() - started) * 1000
            if resp.status_code >= 500:
                raise ProviderError(f"{what}服务 {resp.status_code}", retryable=True)
            if resp.status_code == 429:
                raise ProviderError(
                    f"{what}触发限流 429",
                    retryable=True,
                    retry_after=_retry_after(resp),
                )
            if resp.status_code >= 400:
                detail = resp.text[:300]
                raise ProviderError(f"{what}调用失败 {resp.status_code}: {detail}")
            if elapsed >= SLOW_CALL_MS:
                log.warning("%s 请求慢：%.0fms（第 %d 次）", what, elapsed, attempt + 1)
            try:
                return resp.json()
            except ValueError as exc:
                raise ProviderError(f"{what}返回的不是 JSON", retryable=True) from exc
        except (httpx.HTTPError, ProviderError) as exc:
            elapsed = (time.perf_counter() - started) * 1000
            last = exc
            retryable = exc.retryable if isinstance(exc, ProviderError) else True
            if not retryable:
                log.warning("%s 调用失败：%.0fms %s", what, elapsed, exc)
                raise
            if attempt >= 2:
                break
            delay = RETRY_BASE_DELAY_S * (attempt + 1)
            if isinstance(exc, ProviderError) and exc.retry_after is not None:
                delay = min(exc.retry_after, 10.0)
            log.warning(
                "%s 第 %d 次失败：%.0fms，%.1fs 后重试：%s", what, attempt + 1, elapsed, delay, exc
            )
            await asyncio.sleep(delay)
    raise ProviderError(f"{what}请求失败：{last}", retryable=True)


def _retry_after(resp: httpx.Response) -> float | None:
    """供应商 429 的 Retry-After（秒）；缺失或非数字时返回 None 走默认退避。"""
    value = resp.headers.get("retry-after", "").strip()
    if value.isdigit():
        return float(value)
    return None

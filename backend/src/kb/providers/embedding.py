"""百炼 embedding：文档/查询向量、query 缓存与单飞。"""

from __future__ import annotations

import hashlib
import math
from functools import partial

from kb.common import observability
from kb.common.cache import TTLCache
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.common.singleflight import SingleFlight
from kb.providers.http import _post_json

# 百炼 embedding 单请求上限，批大小不能超过它
EMBED_BATCH = 10

# 同一 query 在记忆召回、检索工具、重复提问之间复用；key 只存哈希，不存原文
_QUERY_CACHE: TTLCache[tuple[float, ...]] = TTLCache(
    settings.embed_cache_ttl_s, max_items=settings.embed_cache_max_items
)
_QUERY_FLIGHT = SingleFlight(_QUERY_CACHE)


def reset_embed_cache() -> None:
    """清空 query 向量缓存与在途表；测试与手动排查用。"""
    _QUERY_FLIGHT.clear()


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

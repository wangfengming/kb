"""百炼 rerank：按相关性重排候选。"""

from __future__ import annotations

from kb.common import observability
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.providers.http import _post_json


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

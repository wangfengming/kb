import asyncio

import httpx

from kb.main import app
from kb.retrieval import api as search_api
from kb.retrieval.retrieval import Hit, SearchResults


def _get(params: dict[str, str]) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/api/search", params=params)

    return asyncio.run(run())


def test_search_endpoint_returns_hits_terms_and_summary(monkeypatch):
    async def fake_search(query: str, limit: int) -> SearchResults:
        hit = Hit(
            7,
            "doc-1",
            "差旅制度.pdf",
            3,
            "住宿 > 标准",
            "员工住宿标准按城市分级。",
            None,
            0.5,
            0.83,
        )
        return SearchResults([hit], "命中 1 段（rerank）", ["住宿", "标准"], True)

    monkeypatch.setattr(search_api.retrieval, "search_for_display", fake_search)

    resp = _get({"q": " 住宿标准 ", "limit": "5"})

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["query"] == "住宿标准"
    assert payload["terms"] == ["住宿", "标准"]
    assert payload["summary"] == "命中 1 段（rerank）"
    assert payload["reranked"] is True
    assert payload["hits"] == [
        {
            "chunk_id": 7,
            "doc_id": "doc-1",
            "doc_name": "差旅制度.pdf",
            "page": 3,
            "heading_path": "住宿 > 标准",
            "text": "员工住宿标准按城市分级。",
            "score": 0.5,
            "similarity": 0.83,
        }
    ]


def test_search_endpoint_rejects_blank_query():
    resp = _get({"q": "   "})

    assert resp.status_code == 400
    assert resp.json()["detail"] == "检索词不能为空"

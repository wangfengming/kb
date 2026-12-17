import asyncio
import json

import httpx

from kb.common import es
from kb.common.config import settings
from kb.retrieval import es_index, retrieval
from kb.retrieval.types import Hit


def _run_with_es(monkeypatch, handler, action):
    """把 ES 的客户端换成 MockTransport，跑完关掉。"""

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://es")
        monkeypatch.setattr(es, "_client", client)
        try:
            return await action()
        finally:
            await client.aclose()

    return asyncio.run(run())


def test_es_search_filters_doc_ids_and_parses_hits(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"hits": {"hits": [{"_id": "7", "_score": 3.5}]}})

    matches = _run_with_es(monkeypatch, handler, lambda: es_index.search("住宿标准", ["doc-a"], 5))

    assert matches == [(7, 3.5)]
    assert seen["body"]["query"]["bool"]["filter"] == [{"terms": {"doc_id": ["doc-a"]}}]


def test_es_search_without_doc_filter_has_empty_filter(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"hits": {"hits": []}})

    matches = _run_with_es(monkeypatch, handler, lambda: es_index.search("住宿标准", None, 5))

    assert matches == []
    assert seen["body"]["query"]["bool"]["filter"] == []


def test_es_search_skips_request_when_doc_ids_is_empty(monkeypatch):
    """显式传空 doc_ids 表示限定到零篇文档，不该再扫一遍全库。"""
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request.url.path)
        return httpx.Response(200, json={"hits": {"hits": []}})

    matches = _run_with_es(monkeypatch, handler, lambda: es_index.search("住宿标准", [], 5))

    assert matches == []
    assert called == []


def test_es_analyze_query_uses_field_and_dedupes_tokens(monkeypatch):
    """高亮词必须走索引的查询分词器，不能拿原始 query 直接切字。"""
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        tokens = [{"token": "住宿"}, {"token": "标准"}, {"token": "住宿"}]
        return httpx.Response(200, json={"tokens": tokens})

    terms = _run_with_es(monkeypatch, handler, lambda: es_index.analyze_query("住宿标准"))

    assert terms == ["住宿", "标准"]
    assert seen["path"] == f"/{settings.es_index}/_analyze"
    assert seen["body"] == {"field": "text", "text": "住宿标准"}


def test_es_analyze_query_failure_returns_empty(monkeypatch):
    """高亮是增强项：分词接口挂了不能把整次检索带失败。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    assert _run_with_es(monkeypatch, handler, lambda: es_index.analyze_query("住宿")) == []


def test_es_analyze_query_malformed_response_returns_empty(monkeypatch):
    """ES 返回 200 但结构不对时也按不可用降级，不能抛到接口层。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    assert _run_with_es(monkeypatch, handler, lambda: es_index.analyze_query("住宿")) == []


def test_query_terms_drops_single_char_noise(monkeypatch):
    async def fake_analyze(query: str) -> list[str]:
        return ["差旅", "是", "什么"]

    monkeypatch.setattr(es_index, "analyze_query", fake_analyze)

    assert asyncio.run(retrieval.query_terms("差旅是什么")) == ["差旅", "什么"]


def test_query_terms_falls_back_to_punctuation_split(monkeypatch):
    async def fake_analyze(query: str) -> list[str]:
        return []

    monkeypatch.setattr(es_index, "analyze_query", fake_analyze)

    assert asyncio.run(retrieval.query_terms("住宿标准，差旅/报销")) == ["住宿标准", "差旅", "报销"]


def test_es_bulk_raises_when_any_item_fails(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = {"errors": True, "items": [{"index": {"error": {"type": "mapper"}}}]}
        return httpx.Response(200, json=payload)

    def action():
        return es_index.index_document("doc-a", 1, [(1, "正文")])

    try:
        _run_with_es(monkeypatch, handler, action)
    except RuntimeError as exc:
        assert "失败 1 条" in str(exc)
    else:  # 有失败条目却静默返回，会让索引与 PG 长期不一致
        raise AssertionError("批量写入有错误却没有抛异常")


def test_es_write_paths_use_write_timeout_search_uses_read_timeout(monkeypatch):
    """写要能等 refresh，读不能把一次问答拖到写超时。"""
    timeouts: dict[str, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts[request.url.path] = request.extensions["timeout"]
        if request.url.path.endswith("/_bulk"):
            return httpx.Response(200, json={"errors": False, "items": []})
        return httpx.Response(200, json={"hits": {"hits": []}})

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://es")
        monkeypatch.setattr(es, "_client", client)
        try:
            await es_index.index_document("doc-a", 1, [(1, "正文")])
            await es_index.search("住宿标准", None, 5)
        finally:
            await client.aclose()

    asyncio.run(run())

    assert timeouts[f"/{settings.es_index}/_bulk"]["read"] == settings.es_write_timeout_s
    assert timeouts[f"/{settings.es_index}/_search"]["read"] == settings.es_search_timeout_s


def test_es_index_document_writes_first_then_prunes_older_versions(monkeypatch):
    """覆盖入库必须先写新版本再删旧版本，顺序反了并发旧任务会把新条目删掉。"""
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.content.decode()))
        return httpx.Response(200, json={"errors": False, "items": [{"index": {"status": 201}}]})

    def action():
        return es_index.index_document("doc-a", 3, [(7, "正文")])

    _run_with_es(monkeypatch, handler, action)

    assert calls[0][0].endswith("/_bulk")
    assert calls[1][0].endswith("/_delete_by_query")
    assert '"version": 3' in calls[0][1]
    prune = json.loads(calls[1][1])
    assert {"range": {"version": {"lt": 3}}} in prune["query"]["bool"]["filter"]


def test_search_for_display_keeps_hits_and_terms(monkeypatch):
    seen: dict = {}

    async def fake_search(query: str, limit: int | None = None, **kwargs):
        seen["limit"] = limit
        seen.update(kwargs)
        return retrieval.SearchOutcome(
            [Hit(1, "a", "技术手册", None, None, "正文", None, 0.9)],
            "命中 1 段（rerank）",
            reranked=True,
        )

    async def fake_terms(query: str) -> list[str]:
        return ["住宿"]

    monkeypatch.setattr(retrieval, "search_knowledge", fake_search)
    monkeypatch.setattr(retrieval, "query_terms", fake_terms)

    result = asyncio.run(retrieval.search_for_display("住宿", 5))

    assert [hit.id for hit in result.hits] == [1]
    assert result.summary == "命中 1 段（rerank）"
    assert result.terms == ["住宿"]
    assert result.reranked is True
    assert seen == {"limit": 5}

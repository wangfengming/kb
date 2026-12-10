import asyncio
import json
from types import SimpleNamespace

import httpx

from kb.chat.tools import Citations, format_hits
from kb.common.config import settings
from kb.retrieval import es_index, retrieval
from kb.retrieval.retrieval import Hit, _diversify, _union, search_knowledge


def _hit(chunk_id: int, doc_id: str, text: str = "正文", similarity: float = 0.0) -> Hit:
    return Hit(chunk_id, doc_id, f"文档{doc_id}", 1, None, text, None, 0.0, similarity)


def _row(chunk_id: int, doc_id: str, text: str = "正文") -> dict:
    # db 层返回 SQLAlchemy Row（属性访问），mock 对齐同一语义
    return SimpleNamespace(
        id=chunk_id,
        doc_id=doc_id,
        doc_name=f"文档{doc_id}",
        page=1,
        heading_path=None,
        text=text,
        parent_text=None,
    )


class _FakeConn:
    """只实现 keyword_search 用到的那一条回表查询。"""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    async def execute(self, stmt: object, params: dict) -> "_FakeResult":
        return _FakeResult(self.rows)


class _FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def fetchall(self) -> list[dict]:
        return self.rows


def _run_with_es(monkeypatch, handler, action):
    """把 es_index 的客户端换成 MockTransport，跑完关掉。"""

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://es")
        monkeypatch.setattr(es_index, "_client", client)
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
        monkeypatch.setattr(es_index, "_client", client)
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


def test_keyword_search_keeps_es_order(monkeypatch):
    async def fake_search(query: str, doc_ids: list[str] | None, limit: int):
        return [(3, 2.0), (1, 1.0)]

    monkeypatch.setattr(es_index, "search", fake_search)
    conn = _FakeConn([_row(1, "a"), _row(3, "b")])
    hits = asyncio.run(retrieval.keyword_search(conn, "q", None, 5))

    assert [hit.id for hit in hits] == [3, 1]


def test_keyword_search_drops_chunks_missing_in_pg(monkeypatch):
    """ES 里可能残留已删或未 ready 的切片，回表拿不到就要丢弃。"""

    async def fake_search(query: str, doc_ids: list[str] | None, limit: int):
        return [(1, 2.0), (9, 1.0)]

    monkeypatch.setattr(es_index, "search", fake_search)
    conn = _FakeConn([_row(1, "a")])
    hits = asyncio.run(retrieval.keyword_search(conn, "q", None, 5))

    assert [hit.id for hit in hits] == [1]


def test_union_keeps_rrf_and_vector_hits_without_duplicates():
    fused = [_hit(1, "a"), _hit(2, "a"), _hit(3, "a")]
    vector = [_hit(2, "a"), _hit(4, "b")]
    hits = _union(fused, vector)
    assert [hit.id for hit in hits] == [1, 2, 3, 4]


def test_diversify_caps_chunks_per_document():
    hits = [_hit(1, "a"), _hit(2, "a"), _hit(3, "a"), _hit(4, "b")]
    assert [hit.id for hit in _diversify(hits, 4)] == [1, 2, 3, 4]


def test_format_hits_adds_citation_and_truncates():
    citations = Citations()
    text = format_hits([_hit(1, "a", "x" * 900)], citations)
    assert citations.items[0]["doc_name"] == "文档a"
    assert len(text) <= 700


def _fake_search(monkeypatch, keyword_hits, vector_hits):
    async def fake_engine():
        return None

    async def fake_recall(engine, query, vector, doc_ids):
        return keyword_hits, vector_hits, ""

    monkeypatch.setattr(retrieval, "get_engine", fake_engine)
    monkeypatch.setattr(retrieval, "_recall", fake_recall)


def test_keyword_hits_survive_vector_similarity_threshold(monkeypatch):
    """关键词命中的 BM25 分数与余弦量纲不同，不能套向量阈值。"""
    keyword = [_hit(1, "a", similarity=0.05)]
    vector = [_hit(2, "b", similarity=0.9), _hit(3, "b", similarity=0.1)]
    _fake_search(monkeypatch, keyword, vector)

    outcome = asyncio.run(search_knowledge("住宿标准", query_vector=[0.1], reuse_vector=True))

    assert [hit.id for hit in outcome.hits] == [1, 2]


def test_weak_vector_hits_alone_report_low_relevance(monkeypatch):
    _fake_search(monkeypatch, [], [_hit(2, "b", similarity=0.1)])

    outcome = asyncio.run(search_knowledge("住宿标准", query_vector=[0.1], reuse_vector=True))

    assert outcome.hits == []
    assert outcome.summary == "证据相关性不足"

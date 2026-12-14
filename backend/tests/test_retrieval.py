import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from kb.chat.generation.evidence import Citations, format_hits
from kb.common import es
from kb.common.config import Settings, settings
from kb.retrieval import es_index, retrieval
from kb.retrieval.fusion import diversify, union
from kb.retrieval.retrieval import search_knowledge
from kb.retrieval.types import Hit


def test_settings_rejects_weak_score_below_floor():
    """弱证据线低于丢弃线时，“证据偏弱”永远不出现，提示等于静默失效。"""
    with pytest.raises(ValidationError):
        Settings(rerank_score_floor=0.30, rerank_weak_score=0.20)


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
        ord=chunk_id,
    )


class _FakeConn:
    """只实现 retrieval 用到的回表与向量查询。"""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute(self, stmt: object, params: dict | None = None) -> "_FakeResult":
        self.calls.append((str(stmt), params or {}))
        return _FakeResult(self.rows)

    def begin(self) -> "_FakeTx":
        return _FakeTx()


class _FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def fetchall(self) -> list[dict]:
        return self.rows


class _FakeTx:
    """vector_search 里的 SET LOCAL 事务；没有需要断言的语义。"""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


class _RecordingEngine:
    """记录 statement 与参数，用来断言后文补读的窗口过滤。"""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, dict]] = []

    def connect(self) -> "_RecordingConnect":
        return _RecordingConnect(self)


class _RecordingConnect:
    def __init__(self, engine: _RecordingEngine) -> None:
        self.engine = engine

    async def __aenter__(self) -> "_RecordingConnect":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, stmt: object, params: dict | None = None) -> "_FakeResult":
        self.engine.calls.append((str(stmt), params or {}))
        return _FakeResult(self.engine.rows)


class _FakeEngine:
    """只提供 connect()；记录同时被占用的连接数峰值。"""

    def __init__(self, *row_sets: list[dict]) -> None:
        self._row_sets = list(row_sets)
        self.checked_out = 0
        self.peak = 0

    def connect(self) -> "_FakeConnect":
        return _FakeConnect(self)

    def take_rows(self) -> list[dict]:
        return self._row_sets.pop(0) if self._row_sets else []


class _FakeConnect:
    def __init__(self, engine: _FakeEngine) -> None:
        self.engine = engine

    async def __aenter__(self) -> _FakeConn:
        self.engine.checked_out += 1
        self.engine.peak = max(self.engine.peak, self.engine.checked_out)
        return _FakeConn(self.engine.take_rows())

    async def __aexit__(self, *exc: object) -> None:
        self.engine.checked_out -= 1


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


def test_search_for_display_keeps_hits_and_terms(monkeypatch):
    seen: dict = {}

    async def fake_search(query: str, limit: int | None = None, **kwargs):
        seen["limit"] = limit
        seen.update(kwargs)
        return retrieval.SearchOutcome([_hit(1, "a")], "命中 1 段（rerank）", reranked=True)

    async def fake_terms(query: str) -> list[str]:
        return ["住宿"]

    monkeypatch.setattr(retrieval, "search_knowledge", fake_search)
    monkeypatch.setattr(retrieval, "query_terms", fake_terms)

    result = asyncio.run(retrieval.search_for_display("住宿", 5))

    assert [hit.id for hit in result.hits] == [1]
    assert result.summary == "命中 1 段（rerank）"
    assert result.terms == ["住宿"]
    assert result.reranked is True
    assert seen == {"limit": 5, "union_k": 5}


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


def test_hydrate_sql_drops_doc_filter_without_scope():
    """没限定文档时不带 doc_id 条件，参数里也不该出现 doc_ids。"""
    conn = _FakeConn([_row(1, "a")])
    asyncio.run(retrieval.hydrate_hits(conn, [(1, 1.0)], None))

    sql, params = conn.calls[0]
    assert "doc_id = ANY" not in sql
    assert "doc_ids" not in params


def test_hydrate_sql_binds_doc_ids_only_when_scoped():
    conn = _FakeConn([_row(1, "a")])
    asyncio.run(retrieval.hydrate_hits(conn, [(1, 1.0)], ["doc-a"]))

    sql, params = conn.calls[0]
    assert "chunks.doc_id = ANY (:doc_ids)" in sql
    assert params["doc_ids"] == ["doc-a"]


def test_empty_doc_ids_short_circuits_without_query():
    """显式空 doc_ids 表示限定到零篇：不查库，也不空转一次 HNSW 扫描。"""
    conn = _FakeConn([])

    assert asyncio.run(retrieval.hydrate_hits(conn, [(1, 1.0)], [])) == []
    assert asyncio.run(retrieval.vector_search(conn, [0.1, 0.2], [], 5)) == []
    assert conn.calls == []


def test_vector_sql_switches_on_doc_scope():
    """限定了文档才带 doc_id 条件，好让 planner 用上 chunks_doc。"""
    conn = _FakeConn([_vec_row(1, "a", 0.9)])
    asyncio.run(retrieval.vector_search(conn, [0.1], None, 5))
    sql, params = conn.calls[-1]
    assert "doc_id = ANY" not in sql
    assert "doc_ids" not in params

    conn = _FakeConn([_vec_row(1, "a", 0.9)])
    asyncio.run(retrieval.vector_search(conn, [0.1], ["doc-a"], 5))
    sql, params = conn.calls[-1]
    assert "chunks.doc_id = ANY (:doc_ids)" in sql
    assert params["doc_ids"] == ["doc-a"]


def test_union_keeps_rrf_and_vector_hits_without_duplicates():
    fused = [_hit(1, "a"), _hit(2, "a"), _hit(3, "a")]
    vector = [_hit(2, "a"), _hit(4, "b")]
    hits = union(fused, vector, 3)
    assert [hit.id for hit in hits] == [1, 2, 3, 4]


def test_union_uses_the_requested_size_for_display_search():
    """检索页要 10 条时不能仍被默认的 3+3 并集截住。"""
    fused = [_hit(i, "a") for i in range(1, 8)]
    vector = [_hit(i, "b") for i in range(8, 15)]

    assert len(union(fused, vector, 6)) == 12


def test_vector_sql_filters_degenerate_chunks():
    """1 字符的解析残渣不能进候选，重排会把它顶到前面。"""
    conn = _FakeConn([])
    asyncio.run(retrieval.vector_search(conn, [0.1], None, 5))

    sql, params = conn.calls[-1]
    assert "length(chunks.text) >= :min_chars" in sql
    assert params["min_chars"] > 0
    # 向量按列类型绑定成 list，序列化交给 pgvector，不再手工格式化字符串
    assert params["vec"] == [0.1]


def test_follow_up_stmt_binds_doc_and_window():
    """窗口与文档过滤必须落在 SQL 里，不能取整篇后回 Python 再筛。"""
    engine = _RecordingEngine([_row(11, "a")])
    hit = asyncio.run(retrieval._follow_up_hit(engine, "doc-a", [(10, 12)], set()))

    assert hit is not None and hit.id == 11
    sql, params = engine.calls[0]
    assert "chunks.doc_id = :doc_id" in sql
    assert "chunks.ord > :lo" in sql
    assert "chunks.ord <= :hi" in sql
    assert params["doc_id"] == "doc-a"
    assert (params["lo"], params["hi"]) == (10, 12)


def test_rerank_runs_when_candidates_exceed_context(monkeypatch):
    """候选多于最终条数就重排；门槛不能再把小库的精度层关掉。"""
    keyword = [_hit(i, "a") for i in range(1, 6)]
    _fake_search(monkeypatch, keyword, [])
    seen: dict[str, int] = {}

    async def fake_rerank(query: str, candidates: list[Hit]):
        seen["n"] = len(candidates)
        return candidates[:4], "", True

    monkeypatch.setattr(retrieval, "rerank", fake_rerank)
    outcome = asyncio.run(search_knowledge("q", query_vector=[0.1], reuse_vector=True))

    assert seen["n"] == 5
    assert outcome.reranked


def test_rerank_failure_summary_is_local_fusion(monkeypatch):
    """重排失败回退 RRF 时，摘要不能仍写“rerank”。"""
    keyword = [_hit(i, "a") for i in range(1, 6)]
    _fake_search(monkeypatch, keyword, [])

    async def fake_rerank(query: str, candidates: list[Hit]):
        return candidates[:4], "rerank 超时或失败，已回退 RRF", False

    monkeypatch.setattr(retrieval, "rerank", fake_rerank)
    outcome = asyncio.run(search_knowledge("q", query_vector=[0.1], reuse_vector=True))

    assert "本地融合" in outcome.summary
    assert "已回退 RRF" in outcome.summary


def test_diversify_caps_chunks_per_document():
    hits = [_hit(1, "a"), _hit(2, "a"), _hit(3, "a"), _hit(4, "b")]
    assert [hit.id for hit in diversify(hits, 4)] == [1, 2, 3, 4]


def test_format_hits_adds_citation_and_truncates():
    citations = Citations()
    text = format_hits([_hit(1, "a", "x" * 1500)], citations)
    assert citations.items[0]["doc_name"] == "文档a"
    assert len(text) <= 1100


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


def _vec_row(chunk_id: int, doc_id: str, similarity: float) -> SimpleNamespace:
    row = _row(chunk_id, doc_id)
    row.similarity = similarity
    return row


def test_recall_holds_at_most_one_connection(monkeypatch):
    """ES 是 HTTP 请求：等它时不占连接，向量召回与回表各短取一条，峰值 1。"""

    async def fake_search(query: str, doc_ids: list[str] | None, limit: int):
        await asyncio.sleep(0.05)
        return [(1, 2.0)]

    monkeypatch.setattr(es_index, "search", fake_search)
    # 第一次取连接是向量召回，第二次是回表
    engine = _FakeEngine([_vec_row(2, "b", 0.9)], [_row(1, "a")])

    keyword_hits, vector_hits, fallback = asyncio.run(
        retrieval._recall(engine, "q", [0.1, 0.2], None)
    )

    assert engine.peak == 1
    assert [hit.id for hit in keyword_hits] == [1]
    assert [hit.id for hit in vector_hits] == [2]
    assert fallback == ""


def test_recall_keeps_vector_hits_when_es_fails(monkeypatch):
    """ES 挂了只丢关键词这一路，向量结果照常返回。"""

    async def fake_search(query: str, doc_ids: list[str] | None, limit: int):
        raise RuntimeError("ES 挂了")

    monkeypatch.setattr(es_index, "search", fake_search)
    engine = _FakeEngine([_vec_row(2, "b", 0.9)])

    keyword_hits, vector_hits, fallback = asyncio.run(
        retrieval._recall(engine, "q", [0.1, 0.2], None)
    )

    assert keyword_hits == []
    assert [hit.id for hit in vector_hits] == [2]
    assert fallback == "关键词不可用"


def test_recall_without_vector_reports_keyword_only(monkeypatch):
    async def fake_search(query: str, doc_ids: list[str] | None, limit: int):
        return [(1, 2.0)]

    monkeypatch.setattr(es_index, "search", fake_search)
    # 没有向量时不取连接跑向量，只剩回表那一次
    engine = _FakeEngine([_row(1, "a")])

    keyword_hits, vector_hits, fallback = asyncio.run(retrieval._recall(engine, "q", None, None))

    assert [hit.id for hit in keyword_hits] == [1]
    assert vector_hits == []
    assert fallback == "向量不可用，已降级为关键词"

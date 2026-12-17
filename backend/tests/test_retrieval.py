import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from kb.chat.generation.evidence import Citations, format_hits
from kb.common.config import Settings, settings
from kb.retrieval import es_index, retrieval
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


def test_keyword_search_keeps_es_order(monkeypatch):
    async def fake_search(query: str, doc_ids: list[str] | None, limit: int):
        return [(3, 2.0), (1, 1.0)]

    monkeypatch.setattr(es_index, "search", fake_search)
    conn = _FakeConn([_row(1, "a"), _row(3, "b")])
    hits = asyncio.run(retrieval.keyword_search(conn, "q", None, 5))

    assert [hit.id for hit in hits] == [3, 1]
    assert [hit.similarity for hit in hits] == [0.0, 0.0]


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


def test_candidates_below_rerank_threshold_keep_rrf_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跳过重排时，保留向量独有命中和融合后排第 4 的关键词命中。"""
    monkeypatch.setattr(settings, "rerank_min_candidates", 5)
    monkeypatch.setattr(settings, "retrieval_context_k", 4)
    monkeypatch.setattr(settings, "retrieval_min_similarity", 0.42)
    keyword = [_hit(1, "a"), _hit(2, "b"), _hit(3, "c")]
    vector = [_hit(4, "d", similarity=0.9), _hit(1, "a", similarity=0.8)]
    _fake_search(monkeypatch, keyword, vector)

    outcome = asyncio.run(search_knowledge("q", query_vector=[0.1]))

    assert not outcome.reranked
    assert [hit.id for hit in outcome.hits] == [1, 4, 2, 3]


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


def test_rerank_at_threshold_applies_document_cap_before_truncating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重排后，前四条都在同文档时，第五条可作为另一篇文档的证据。"""
    monkeypatch.setattr(settings, "rerank_min_candidates", 5)
    monkeypatch.setattr(settings, "retrieval_max_per_doc", 3)
    keyword = [_hit(i, "a") for i in range(1, 5)] + [_hit(5, "b")]
    _fake_search(monkeypatch, keyword, [])

    async def fake_rerank(query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
        assert len(documents) == 5
        return [(index, 0.9 - 0.05 * index) for index in range(len(documents))]

    monkeypatch.setattr(retrieval.providers, "rerank", fake_rerank)
    outcome = asyncio.run(search_knowledge("q", query_vector=[0.1], limit=4))

    assert outcome.reranked
    assert [hit.id for hit in outcome.hits] == [1, 2, 3, 5]


def test_rerank_timeout_falls_back_to_full_rrf_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """重排失败时，按返回上限取 RRF 结果并使用融合分。"""
    monkeypatch.setattr(settings, "rerank_min_candidates", 5)
    monkeypatch.setattr(settings, "rerank_top_n", 3)
    keyword = [_hit(i, "a") for i in range(1, 6)]
    _fake_search(monkeypatch, keyword, [])

    async def fake_rerank(query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
        raise TimeoutError("测试重排超时")

    monkeypatch.setattr(retrieval.providers, "rerank", fake_rerank)
    outcome = asyncio.run(search_knowledge("q", query_vector=[0.1], limit=4))

    assert [hit.id for hit in outcome.hits] == [1, 2, 3, 4]
    assert outcome.reranked is False
    assert "本地融合" in outcome.summary
    assert "已回退 RRF" in outcome.summary


@pytest.mark.parametrize("limit", [4, 5, 10])
def test_rerank_rejected_hits_stay_excluded(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    """重排给出低分后应返回空证据，避免 RRF 把低分切片带回来。"""
    monkeypatch.setattr(settings, "rerank_min_candidates", 5)
    monkeypatch.setattr(settings, "rerank_score_floor", 0.30)
    _fake_search(monkeypatch, [_hit(i, "a") for i in range(1, 6)], [])

    async def fake_rerank(query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
        return [(index, 0.1) for index in range(len(documents))]

    monkeypatch.setattr(retrieval.providers, "rerank", fake_rerank)

    outcome = asyncio.run(search_knowledge("q", query_vector=[0.1], limit=limit))
    assert outcome.hits == []
    assert outcome.summary == "证据相关性不足"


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

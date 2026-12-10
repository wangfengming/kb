import asyncio

from kb.chat.tools import Citations, format_hits
from kb.common.service import retrieval
from kb.common.service.retrieval import Hit, _diversify, _union, search_knowledge
from kb.common.utils.text import query_terms, token_counts


def test_cjk_bigrams():
    terms = query_terms("华北区销售额")
    assert "华北" in terms
    assert "售额" in terms


def test_latin_word_kept_whole():
    terms = query_terms("RGB-2024 型号")
    assert "rgb-2024" in terms


def test_terms_capped_and_single_char_kept():
    assert len(query_terms("一" * 200)) <= 32
    assert query_terms("税") == ["税"]


def test_token_counts_are_reusable_for_index():
    counts = token_counts("住宿标准 800 元")
    assert counts["住宿"] == 1
    assert counts["标准"] == 1
    assert counts["元"] == 1
    assert counts["800"] == 1
    assert sum(counts.values()) == 5


def _hit(chunk_id: int, doc_id: str, text: str = "正文", similarity: float = 0.0) -> Hit:
    return Hit(chunk_id, doc_id, f"文档{doc_id}", 1, None, text, None, 0.0, similarity)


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
    async def fake_pool():
        return None

    async def fake_recall(pool, query, vector, doc_ids):
        return keyword_hits, vector_hits, ""

    monkeypatch.setattr(retrieval, "get_pool", fake_pool)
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

"""证据扩展：同文档补位、后文补读与工具结果预算。"""

import asyncio
from types import SimpleNamespace

import pytest

from kb.chat.generation.evidence import Citations, format_hits, quality_note
from kb.common.config import settings
from kb.retrieval import retrieval
from kb.retrieval.fusion import diversify
from kb.retrieval.retrieval import _pick_follow_up, search_knowledge
from kb.retrieval.types import Hit, SearchOutcome


def _hit(chunk_id: int, doc_id: str, text: str = "正文", score: float = 0.0) -> Hit:
    return Hit(chunk_id, doc_id, f"文档{doc_id}", 1, None, text, None, score)


def test_diversify_fills_budget_when_only_one_document_matches():
    """只有一篇相关文档时，同文档上限是软上限，不能把证据位空着。"""
    hits = [_hit(i, "a") for i in range(1, 7)]
    assert [hit.id for hit in diversify(hits, 6)] == [1, 2, 3, 4, 5, 6]


def test_diversify_keeps_other_documents_ahead_of_overflow():
    """有可选文档时先保多样性：第 4 条同文档要让位给第 1 条其他文档。"""
    hits = [_hit(1, "a"), _hit(2, "a"), _hit(3, "a"), _hit(4, "a"), _hit(5, "b")]
    assert [hit.id for hit in diversify(hits, 4)] == [1, 2, 3, 5]


def test_format_hits_drops_whole_blocks_over_budget(monkeypatch):
    """超出预算时丢整条并说明，不给模型半句证据。"""
    monkeypatch.setattr(settings, "tool_max_chars", 120)
    citations = Citations()
    text = format_hits([_hit(1, "a", "x" * 100), _hit(2, "a", "y" * 100)], citations)
    assert "[1]" in text
    assert "[2]" not in text
    assert "另有 1 条" in text


def test_format_hits_keeps_score_only_for_ranked_blocks():
    """补读块没有 rerank 分：不渲染成“相关度 0”，正常证据保留分数。"""
    citations = Citations()
    format_hits([_hit(1, "a", "正文", score=0.6), _hit(2, "a", "补读", score=0.0)], citations)
    assert citations.items[0]["score"] == 0.6
    assert "score" not in citations.items[1]


def test_format_hits_keeps_full_chunk_text_for_citation_panel(monkeypatch):
    """引用面板要能展开整段切片：snippet 给全文，不跟随给模型用的截断长度。"""
    monkeypatch.setattr(settings, "tool_hit_chars", 100)
    citations = Citations()
    text = "切" * 500
    rendered = format_hits([_hit(1, "a", text)], citations)

    assert citations.items[0]["snippet"] == text
    assert text not in rendered


def test_format_hits_skips_seen_chunks_and_marks_only_shown():
    """跨查询去重：已展示的切片不再发给模型，也不重复分配引用编号。"""
    seen = {1}
    citations = Citations()
    text = format_hits([_hit(1, "a", "旧证据"), _hit(2, "a", "新证据")], citations, seen_ids=seen)

    assert "旧证据" not in text
    assert "新证据" in text
    assert "与前文重复" in text
    assert seen == {1, 2}
    assert len(citations.items) == 1


def test_format_hits_does_not_mark_budget_skipped_as_seen(monkeypatch):
    """超预算没展示的切片不算已读，后续查询还可以补进来。"""
    monkeypatch.setattr(settings, "tool_max_chars", 120)
    seen: set[int] = set()

    format_hits([_hit(1, "a", "x" * 100), _hit(2, "a", "y" * 100)], Citations(), seen_ids=seen)

    assert seen == {1}


def test_quality_note_reports_weak_and_strong_scores():
    """重排分是唯一可比的置信度：刚过门槛要提示偏弱，高分不额外制造犹豫。"""
    weak = quality_note(SearchOutcome([_hit(1, "a", score=0.32)], "命中 1 段", reranked=True))
    strong = quality_note(SearchOutcome([_hit(1, "a", score=0.82)], "命中 1 段", reranked=True))

    assert "0.32" in weak
    assert "偏弱" in weak
    assert "0.82" in strong
    assert "偏弱" not in strong


def test_quality_note_explains_missing_rerank():
    """rerank 失败后分数还是 RRF 量纲，不能当成“相关度 0.02”报给模型。"""
    note = quality_note(SearchOutcome([_hit(1, "a", score=0.016)], "命中 1 段", reranked=True))

    assert "未重排" in note
    assert "0.02" not in note


def test_format_hits_puts_quality_before_evidence():
    text = format_hits([_hit(1, "a")], Citations(), quality="相关度：最高 0.31/1.00。")

    assert text.startswith("相关度：")
    assert "[1]" in text


def test_pick_follow_up_takes_latest_in_window():
    """补读取窗口内最靠后的一块：问结局时越靠后越接近收尾。"""
    rows = [
        SimpleNamespace(id=1, ord=10),
        SimpleNamespace(id=2, ord=12),
        SimpleNamespace(id=3, ord=15),
    ]
    assert _pick_follow_up(rows, [(11, 13)], set()).id == 2
    assert _pick_follow_up(rows, [(11, 13)], {2}) is None


def test_follow_up_runs_only_for_ending_questions(monkeypatch):
    """补读只对问答侧、只在收尾类问题触发。"""
    _fake_search(monkeypatch, [_hit(i, "a") for i in range(1, 6)], [])
    calls: list[int] = []

    async def fake_rerank(query: str, candidates: list[Hit]):
        return candidates, "", True

    async def fake_follow_up(engine, hits, limit):
        calls.append(limit)
        return hits, 0

    monkeypatch.setattr(retrieval, "rerank", fake_rerank)
    monkeypatch.setattr(retrieval, "_append_follow_up", fake_follow_up)

    asyncio.run(
        search_knowledge("银角大王 结局", query_vector=[0.1], reuse_vector=True, follow_up=True)
    )
    assert calls

    calls.clear()
    asyncio.run(
        search_knowledge("银角大王 是谁", query_vector=[0.1], reuse_vector=True, follow_up=True)
    )
    assert not calls

    asyncio.run(search_knowledge("银角大王 结局", query_vector=[0.1], reuse_vector=True))
    assert not calls


def test_follow_up_count_is_exposed_on_outcome(monkeypatch):
    """工具层要知道这次是否真的补读到了后文，才能决定还劝不劝模型读整篇。"""
    _fake_search(monkeypatch, [_hit(i, "a") for i in range(1, 6)], [])

    async def fake_rerank(query: str, candidates: list[Hit]):
        return candidates, "", True

    async def fake_follow_up(engine, hits, limit):
        return hits, 1

    monkeypatch.setattr(retrieval, "rerank", fake_rerank)
    monkeypatch.setattr(retrieval, "_append_follow_up", fake_follow_up)

    outcome = asyncio.run(
        search_knowledge("银角大王 结局", query_vector=[0.1], reuse_vector=True, follow_up=True)
    )

    assert outcome.follow_up == 1
    assert "补读后文 1 段" in outcome.summary


def _fake_search(monkeypatch, keyword_hits, vector_hits):
    async def fake_engine():
        return None

    async def fake_recall(engine, query, vector, doc_ids):
        return keyword_hits, vector_hits, ""

    monkeypatch.setattr(retrieval, "get_engine", fake_engine)
    monkeypatch.setattr(retrieval, "_recall", fake_recall)


@pytest.mark.parametrize(
    ("vector_failed", "keyword_failed", "expected"),
    [(False, False, "no_match"), (False, True, "degraded"), (True, True, "unavailable")],
)
def test_empty_search_distinguishes_available_and_unavailable_channels(
    monkeypatch, vector_failed, keyword_failed, expected
):
    async def engine():
        return object()

    monkeypatch.setattr(retrieval, "get_engine", engine)
    failed = RuntimeError("测试依赖不可用")

    async def recall(*_args):
        vector_error = failed if vector_failed else None
        keyword_error = failed if keyword_failed else None
        return [], [], retrieval._degrade_reason([0.1], vector_error, keyword_error)

    monkeypatch.setattr(retrieval, "_recall", recall)
    result = asyncio.run(search_knowledge("不存在的内容", query_vector=[0.1]))
    assert result.hits == []
    assert result.status == expected

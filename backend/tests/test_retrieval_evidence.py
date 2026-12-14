"""证据扩展：同文档补位、后文补读与工具结果预算。"""

import asyncio
from types import SimpleNamespace

from kb.chat.generation.tools import Citations, format_hits
from kb.common.config import settings
from kb.retrieval import retrieval
from kb.retrieval.fusion import diversify
from kb.retrieval.retrieval import _pick_follow_up, search_knowledge
from kb.retrieval.types import Hit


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


def _fake_search(monkeypatch, keyword_hits, vector_hits):
    async def fake_engine():
        return None

    async def fake_recall(engine, query, vector, doc_ids):
        return keyword_hits, vector_hits, ""

    monkeypatch.setattr(retrieval, "get_engine", fake_engine)
    monkeypatch.setattr(retrieval, "_recall", fake_recall)

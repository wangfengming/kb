import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kb.chat.utils import ChatEvent
from kb.evals import agent, report, runner
from kb.evals.metrics import aggregate


def test_agent_eval_uses_final_answer_and_named_cited_evidence(monkeypatch):
    async def stream(request, *, is_evaluation):
        assert request.conversation_id == "temporary"
        assert request.web_mode == "off"
        assert is_evaluation is True
        yield ChatEvent("token", {"text": "我先查一下"})
        yield ChatEvent("retract", {})
        yield ChatEvent("token", {"text": "一线城市"})
        yield ChatEvent(
            "meta", {"route": "kb", "sources": [{"doc_name": "制度", "snippet": "800"}]}
        )
        yield ChatEvent("trace", {"steps": [{"kind": "tool", "name": "search_knowledge"}]})
        yield ChatEvent("usage", {"cumulative": {"input_tokens": 90, "output_tokens": 10}})
        yield ChatEvent("done", {"content": "一线城市住宿上限 800 元。[1]"})

    deleted = AsyncMock()
    monkeypatch.setattr(
        agent.conversations_db, "ensure_conversation", AsyncMock(return_value=("temporary", True))
    )
    monkeypatch.setattr(agent.conversations, "delete_conversation", deleted)
    monkeypatch.setattr(agent.chat, "stream_reply", stream)
    ticks = iter([25, 80, 100])
    monkeypatch.setattr(agent, "elapsed_ms", lambda _started: next(ticks))
    case = runner.EvalCase("上限？", "kb", ["制度"], ["800"], evidence_terms=["800"])

    result = asyncio.run(runner._run_case(case, "agent"))

    assert result.agent_ok is True
    assert result.evidence_ok is True
    assert result.first_token_ms == 80
    assert result.tokens == 100
    assert result.tool_calls == 1
    deleted.assert_awaited_once_with("temporary")


def test_default_fixture_scope_uses_content_hash_and_preserves_explicit_scope(
    tmp_path, monkeypatch
):
    fixture = tmp_path / "固定语料.txt"
    fixture.write_text("固定事实", encoding="utf-8")
    (tmp_path / "README.binary").write_bytes(b"ignore")
    digest = agent.storage.digest(fixture)
    list_ready = AsyncMock(
        return_value=[SimpleNamespace(name=fixture.name, content_hash=digest, id="fixture")]
    )
    monkeypatch.setattr(agent.documents_db, "list_ready_by_hashes", list_ready)
    cases = [runner.EvalCase("q1"), runner.EvalCase("q2", doc_ids=["private"])]

    scoped = asyncio.run(agent.scope_fixtures(cases, tmp_path))

    list_ready.assert_awaited_once_with([digest])
    assert [case.doc_ids for case in scoped] == [["fixture"], []]
    assert cases[0].doc_ids is None
    list_ready.return_value = [SimpleNamespace(name=fixture.name, content_hash="wrong", id="other")]
    with pytest.raises(ValueError, match="尚未全部就绪"):
        asyncio.run(agent.scope_fixtures(cases, tmp_path))


def test_agent_eval_rejects_questions_without_checks_before_creating_conversation(monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(agent.conversations_db, "ensure_conversation", create)

    result = asyncio.run(runner._run_case(runner.EvalCase("无断言", route="kb"), "agent"))

    assert result.agent_ok is False
    assert "断言" in (result.error or "")
    create.assert_not_awaited()


def test_agent_report_marks_missing_usage_as_unmeasured():
    case = runner.EvalCase("q", must_include=["800"])
    events = agent.TurnEvents(content="上限 800 元")
    result = agent._score(case, events, 20)
    summary = aggregate([result])
    text = report.render([result], summary, Path("agent.jsonl"), "agent")

    assert result.tokens is None
    assert "已记录 Token：—（用量覆盖 0/1 题）" in text


def test_agent_eval_rejects_citation_whose_passage_lacks_expected_fact():
    case = runner.EvalCase("上限？", "kb", ["制度"], ["800"], evidence_terms=["800"])
    events = agent.TurnEvents(
        "一线城市住宿上限 800 元。[1]",
        "kb",
        [{"doc_name": "制度", "snippet": "其他城市 500 元"}],
    )

    result = agent._score(case, events, 20)

    assert result.answer_ok is True
    assert result.citations_ok is True
    assert result.evidence_ok is False
    assert result.agent_ok is False


def test_agent_eval_cleans_up_after_stream_failure(monkeypatch):
    deleted = AsyncMock()
    monkeypatch.setattr(
        agent.conversations_db, "ensure_conversation", AsyncMock(return_value=("temporary", True))
    )
    monkeypatch.setattr(agent.conversations, "delete_conversation", deleted)
    monkeypatch.setattr(agent, "_collect", AsyncMock(side_effect=RuntimeError("失败")))

    with pytest.raises(RuntimeError, match="失败"):
        asyncio.run(agent.evaluate(runner.EvalCase("上限？", must_include=["800"])))

    deleted.assert_awaited_once_with("temporary")

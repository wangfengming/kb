import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kb.evals import report, runner
from kb.evals.metrics import (
    CaseResult,
    abstain_check,
    aggregate,
    answer_check,
    doc_recall,
    keyword_coverage,
)
from kb.evals.runner import load_cases

DATASET = Path(__file__).resolve().parents[1] / "evals" / "dataset.jsonl"
MULTIHOP = Path(__file__).resolve().parents[1] / "evals" / "multihop.jsonl"


def test_doc_recall_matches_names_with_wrappers():
    assert doc_recall(["差旅制度"], ["《差旅制度》"]) == 1.0
    assert doc_recall(["差旅制度", "报销"], ["差旅制度"]) == 0.5
    assert doc_recall([], ["任意文档"]) is None


def test_keyword_coverage_counts_missing_needles():
    assert keyword_coverage(["800", "华东"], ["标准 800 元", "华东区"]) == 1.0
    assert keyword_coverage(["800", "华南"], ["标准 800 元"]) == 0.5
    assert keyword_coverage([], ["任意正文"]) is None


def test_answer_check_uses_include_and_exclude():
    assert answer_check(["800"], ["1200"], "一线城市 800 元") is True
    assert answer_check(["800"], [], "没有提到") is False
    assert answer_check([], ["1200"], "一线城市 800 元") is True
    assert answer_check([], [], "任意回答") is None


def test_abstain_check_recognizes_missing_evidence_phrasing():
    assert abstain_check("资料里没有找到相关规定。") is True
    assert abstain_check("资料不足，无法确认这一项。") is True
    assert abstain_check("特等奖是 iPhone 一台。") is False


def test_aggregate_skips_missing_metrics():
    results = [
        CaseResult("q1", route_ok=True, recall=1.0, answer_ok=True, latency_ms=10, tokens=5),
        CaseResult("q2", route_ok=False, latency_ms=20, tokens=7),
    ]

    summary = aggregate(results)

    assert summary["route"] == {"total": 2, "correct": 1, "accuracy": 0.5}
    assert summary["retrieval"]["total"] == 1
    assert summary["answer"]["accuracy"] == 1.0
    assert summary["latency_ms"]["p50"] == 15
    assert summary["tokens"] == 12


def test_aggregate_keeps_coverage_without_recall():
    summary = aggregate([CaseResult("q", coverage=0.5)])

    assert summary["retrieval"] == {
        "total": 1,
        "mean_recall": None,
        "mean_coverage": 0.5,
    }


def test_aggregate_counts_plan_and_hops():
    summary = aggregate(
        [
            CaseResult("q1", plan_ok=True, hops=2),
            CaseResult("q2", plan_ok=False, hops=1),
        ]
    )

    assert summary["plan"]["correct"] == 1
    assert summary["plan"]["total"] == 2
    assert summary["plan"]["mean_hops"] == 2.0


def test_aggregate_counts_citation_compliance():
    summary = aggregate([CaseResult("q1", citations_ok=True), CaseResult("q2", citations_ok=False)])

    assert summary["citations"] == {"total": 2, "correct": 1, "accuracy": 0.5}


def test_aggregate_counts_abstain_separately():
    """拒答与答题是两件事：有证据的题不该把拒答率稀释成 0。"""
    summary = aggregate(
        [
            CaseResult("q1", abstain_ok=True),
            CaseResult("q2", abstain_ok=False),
            CaseResult("q3", answer_ok=True),
        ]
    )

    assert summary["abstain"] == {"total": 2, "correct": 1, "accuracy": 0.5}
    assert summary["answer"] == {"total": 1, "correct": 1, "accuracy": 1.0}


def test_min_abstain_threshold_is_enforced():
    """--min-abstain 必须真的进阈值判断，否则 CI 里拒答回归等于没设。"""
    strict = runner._parse_args(["--min-abstain", "0.9"])
    failing = aggregate([CaseResult("q", abstain_ok=False)])
    assert runner._threshold_failed(failing, strict) is True

    loose = runner._parse_args(["--min-abstain", "0.4"])
    half = aggregate([CaseResult("q", abstain_ok=True), CaseResult("r", abstain_ok=False)])
    assert runner._threshold_failed(half, loose) is False


def test_citations_ok_allows_abstain_without_citation():
    """拒答题的证据本来就不相关：不引用不算违规，越界编号仍要拦。"""
    assert runner._citations_ok("资料里没有相关内容。", 3, require_citation=False) is None
    assert runner._citations_ok("资料里没有相关内容。", 3) is False
    assert runner._citations_ok("相关条款见 [9]。", 3, require_citation=False) is False
    assert runner._citations_ok("住宿标准是 800 元 [1]。", 3) is True


def test_shipped_dataset_is_valid():
    cases = load_cases(DATASET)

    assert len(cases) >= 10
    assert all(case.route in {"chat", "kb", "web"} for case in cases)


def test_multihop_dataset_is_valid():
    cases = load_cases(MULTIHOP)

    assert len(cases) >= 3
    assert all(case.must_include for case in cases)


def test_load_cases_reports_line_number(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(
        '{"question": "ok", "route": "kb"}\n{"question": "x", "route": "nope"}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="第 2 行"):
        load_cases(path)


def test_load_cases_reads_expect_abstain(tmp_path):
    path = tmp_path / "abstain.jsonl"
    path.write_text('{"question": "年会抽奖规则", "expect_abstain": true}\n', encoding="utf-8")

    (case,) = load_cases(path)

    assert case.expect_abstain is True


def test_load_cases_rejects_non_bool_expect_abstain(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"question": "年会抽奖规则", "expect_abstain": "yes"}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="expect_abstain 必须是布尔值"):
        load_cases(path)


def test_run_case_scores_abstain_without_evidence(monkeypatch):
    async def fake_search(question, doc_ids, *, limit):
        return SimpleNamespace(hits=[], summary="没有命中")

    async def fake_stream(messages, **kwargs):
        yield ("content", "知识库里没有关于年会抽奖的说明。")
        yield ("usage", {"total_tokens": 8})

    monkeypatch.setattr(runner, "search_knowledge", fake_search)
    monkeypatch.setattr(runner, "providers", SimpleNamespace(stream_chat_with_tools=fake_stream))
    monkeypatch.setattr(runner, "llm_ready", lambda: True)
    case = runner.EvalCase(question="年会抽奖规则是什么", expect_abstain=True)

    result = asyncio.run(runner._run_case(case, "answer"))

    assert result.abstain_ok is True
    assert result.answer_ok is None


def test_run_case_fills_retrieval_metrics(monkeypatch):
    class _Hit:
        doc_name = "差旅制度"
        text = "一线城市住宿标准 800 元"

    async def fake_search(question, doc_ids, *, limit):
        return SimpleNamespace(hits=[_Hit()], summary="", reranked=True)

    monkeypatch.setattr(runner, "search_knowledge", fake_search)
    monkeypatch.setattr(runner, "llm_ready", lambda: False)
    case = runner.EvalCase(question="q", expect_docs=["差旅制度"], must_include=["800"])

    result = asyncio.run(runner._run_case(case, "all"))

    assert result.recall == 1.0
    assert result.coverage == 1.0


def test_run_case_checks_answer_with_rules(monkeypatch):
    class _Hit:
        doc_id = "doc-1"
        doc_name = "差旅制度"
        text = "一线城市住宿标准 800 元"
        page = 1
        heading_path = None
        score = 0.9

    async def fake_search(question, doc_ids, *, limit):
        return SimpleNamespace(hits=[_Hit()], summary="", reranked=True)

    async def fake_stream(messages, **kwargs):
        yield ("content", "一线城市住宿标准 800 元。")
        yield ("usage", {"total_tokens": 12})

    monkeypatch.setattr(runner, "search_knowledge", fake_search)
    monkeypatch.setattr(runner, "providers", SimpleNamespace(stream_chat_with_tools=fake_stream))
    monkeypatch.setattr(runner, "llm_ready", lambda: True)
    case = runner.EvalCase(question="q", must_include=["800"], must_not_include=["1200"])

    result = asyncio.run(runner._run_case(case, "all"))

    assert result.answer_ok is True
    assert result.tokens == 12


def test_row_redacts_question_and_error_when_requested():
    row = report._row(
        CaseResult(question="电话 13800138000", error="邮箱 user@example.com"),
        redact=True,
    )

    assert "13800138000" not in row
    assert "user@example.com" not in row
    assert "[手机号]" in row
    assert "[邮箱]" in row


def test_header_hides_dataset_path_when_redacted():
    header = "\n".join(report._header(Path("/Users/secret/dataset.jsonl"), "answer", redact=True))

    assert "/Users/secret" not in header
    assert "dataset.jsonl" in header


def test_main_redacts_dataset_path_on_load_error(capsys, tmp_path):
    missing = tmp_path / "secret" / "dataset.jsonl"

    code = runner.main(["--dataset", str(missing), "--level", "answer", "--redact"])

    output = capsys.readouterr().out
    assert code == 2
    assert str(missing) not in output
    assert "dataset.jsonl" in output

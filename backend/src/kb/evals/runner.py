"""离线评测入口：路由、检索、回答、多跳计划与端到端 Agent，规则判定。

用法：
    cd backend && uv run python -m kb.evals.runner --level all
    cd backend && uv run python -m kb.evals.runner --level retrieval --limit 20

数据集是 JSONL，每行一题；`expect_docs` / `must_include` 留空的题会跳过对应指标。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from kb import providers
from kb.chat.generation import citation_check
from kb.chat.generation import intent as intent_service
from kb.chat.generation.agent import NO_TOOL_HINT
from kb.chat.generation.evidence import Citations, format_hits, quality_note
from kb.chat.utils import evidence_messages, mode_hint, system_prompt
from kb.common import observability
from kb.common.config import settings
from kb.evals import agent as agent_eval
from kb.evals.metrics import (
    CaseResult,
    abstain_check,
    aggregate,
    answer_check,
    doc_recall,
    keyword_coverage,
)
from kb.evals.report import render, write_report
from kb.retrieval.retrieval import search_knowledge

ROUTES = {"chat", "kb", "web"}
LEVELS = ("route", "retrieval", "answer", "multihop", "agent", "all")
DEFAULT_DATASET = Path(__file__).resolve().parents[3] / "evals" / "dataset.jsonl"
AGENT_DATASET = DEFAULT_DATASET.with_name("agent.jsonl")


@dataclass
class EvalCase:
    """一题及其期望；只校验类型，不校验业务内容。"""

    question: str
    route: str | None = None
    expect_docs: list[str] = field(default_factory=list)
    must_include: list[str] = field(default_factory=list)
    must_not_include: list[str] = field(default_factory=list)
    doc_ids: list[str] | None = None
    # 直接给证据，跳过检索；注入/拒答回归不需要真的往库里传文档
    evidence: list[str] | None = None
    # 库里没有答案的题：回答是否明确说明缺依据，而不是编一个看似合理的结果
    expect_abstain: bool = False
    evidence_terms: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, row: dict, line: int) -> EvalCase:
        question = row.get("question")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"第 {line} 行缺少 question")
        route = row.get("route")
        if route is not None and route not in ROUTES:
            raise ValueError(f"第 {line} 行 route 非法：{route}")
        expect_abstain = row.get("expect_abstain", False)
        if not isinstance(expect_abstain, bool):
            raise ValueError(f"第 {line} 行 expect_abstain 必须是布尔值")
        return cls(
            question=question.strip(),
            route=route,
            expect_docs=_str_list(row, "expect_docs", line),
            must_include=_str_list(row, "must_include", line),
            must_not_include=_str_list(row, "must_not_include", line),
            doc_ids=_optional_str_list(row, "doc_ids", line),
            evidence=_optional_str_list(row, "evidence", line),
            expect_abstain=expect_abstain,
            evidence_terms=_str_list(row, "evidence_terms", line),
        )


def _str_list(row: dict, key: str, line: int) -> list[str]:
    value = row.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"第 {line} 行 {key} 必须是字符串数组")
    return value


def _optional_str_list(row: dict, key: str, line: int) -> list[str] | None:
    if row.get(key) is None:
        return None
    return _str_list(row, key, line)


def load_cases(path: Path) -> list[EvalCase]:
    """读 JSONL；空行与 # 注释行跳过，报错带行号。"""
    cases: list[EvalCase] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"第 {number} 行不是合法 JSON：{exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"第 {number} 行必须是对象")
        cases.append(EvalCase.parse(row, number))
    return cases


def llm_ready() -> bool:
    """stub 模型总返回固定答案，路由与回答评测没有意义。"""
    return settings.llm_provider != "stub" and bool(settings.deepseek_api_key)


async def _eval_route(case: EvalCase) -> CaseResult:
    result, usage = await intent_service.classify_intent(case.question, [])
    if result is None or case.route is None:
        return CaseResult(question=case.question, route_actual=result.intent if result else None)
    return CaseResult(
        question=case.question,
        route_expected=case.route,
        route_actual=result.intent,
        route_ok=result.intent == case.route,
        tokens=int(usage.get("total_tokens") or 0),
    )


async def _eval_retrieval(case: EvalCase) -> CaseResult:
    if case.evidence is not None or (not case.expect_docs and not case.must_include):
        return CaseResult(question=case.question)
    started = time.perf_counter()
    outcome = await search_knowledge(
        case.question, case.doc_ids, limit=settings.retrieval_context_k
    )
    return CaseResult(
        question=case.question,
        recall=doc_recall(case.expect_docs, [hit.doc_name for hit in outcome.hits]),
        coverage=keyword_coverage(case.must_include, [hit.text for hit in outcome.hits]),
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


async def _eval_answer(case: EvalCase) -> CaseResult:
    if not case.must_include and not case.must_not_include and not case.expect_abstain:
        return CaseResult(question=case.question)
    started = time.perf_counter()
    evidence, citations = await _case_evidence(case)
    answer, usage = await _answer_once(
        case.question, evidence, unnumbered_evidence=case.evidence is not None
    )
    return CaseResult(
        question=case.question,
        answer_ok=answer_check(case.must_include, case.must_not_include, answer),
        # 拒答题的证据本来就不相关，回答不引用是合理的，只拦越界编号
        citations_ok=_citations_ok(
            answer, len(citations.items), require_citation=not case.expect_abstain
        ),
        abstain_ok=abstain_check(answer) if case.expect_abstain else None,
        latency_ms=int((time.perf_counter() - started) * 1000),
        tokens=int(usage.get("total_tokens") or 0),
    )


async def _eval_multihop(case: EvalCase) -> CaseResult:
    """检查分类器是否给出可执行计划，并逐个验证子问题的检索覆盖。"""
    started = time.perf_counter()
    result, usage = await intent_service.classify_intent(case.question, [])
    plan = result.sub_questions if result is not None and result.multi_hop else []
    if len(plan) < 2:
        return CaseResult(
            question=case.question,
            plan_ok=False,
            hops=len(plan),
            latency_ms=int((time.perf_counter() - started) * 1000),
            tokens=int(usage.get("total_tokens") or 0),
        )
    texts: list[str] = []
    found: list[str] = []
    for sub_question in plan:
        outcome = await search_knowledge(
            sub_question, case.doc_ids, limit=settings.retrieval_context_k
        )
        texts.append(format_hits(outcome.hits, Citations()))
        found.extend(hit.doc_name for hit in outcome.hits)
    return CaseResult(
        question=case.question,
        plan_ok=True,
        hops=len(plan),
        recall=doc_recall(case.expect_docs, found),
        coverage=keyword_coverage(case.must_include, texts),
        latency_ms=int((time.perf_counter() - started) * 1000),
        tokens=int(usage.get("total_tokens") or 0),
    )


async def _case_evidence(case: EvalCase) -> tuple[str, Citations]:
    """构造评测用证据；同时返回引用容器，供回答的引用校验使用。"""
    if case.evidence is not None:
        return "\n\n".join(case.evidence), Citations()
    outcome = await search_knowledge(
        case.question, case.doc_ids, limit=settings.retrieval_context_k
    )
    citations = Citations()
    # 与线上工具结果保持一致：证据前带相关度说明，评测才测到线上实际看到的输入
    return format_hits(outcome.hits, citations, quality=quality_note(outcome)), citations


def _citations_ok(answer: str, total: int, *, require_citation: bool = True) -> bool | None:
    """引用合规：越界一律不合规；「有证据却零引用」只在题目要求作答时才算。

    口径与 `citation_check.note` 一致：明确说「资料里没有」的回答可以不引用。
    没有证据（total=0）时也无从判断是否该标注，返回 None 让汇总跳过这一题。
    """
    report = citation_check.check_answer(answer, total)
    if report.unknown:
        return False
    if report.is_missing:
        return False if require_citation else None
    return None if not total else True


async def _answer_once(
    question: str, evidence: str, *, unnumbered_evidence: bool = False
) -> tuple[str, dict]:
    """固定温度 0 生成一次回答；返回正文与 usage。"""
    parts: list[str] = []
    usage: dict = {}
    messages: list[dict] = [
        {"role": "system", "content": system_prompt()},
        {"role": "system", "content": mode_hint("kb")},
    ]
    messages.extend(evidence_messages(question, evidence))
    # 与 agent 最后一步同一句约束，而且必须放在证据之后：放前面时模型仍会按
    # mode_hint 去调工具，把工具调用标记当成正文吐出来
    messages.append({"role": "system", "content": NO_TOOL_HINT})
    if unnumbered_evidence:
        messages.append(
            {
                "role": "system",
                "content": "本轮证据没有引用编号。可说明依据来自给定资料，不要添加数字引用。",
            }
        )
    async for kind, payload in providers.stream_chat_with_tools(messages, temperature=0):
        if kind == "content":
            parts.append(str(payload))
        elif kind == "usage" and isinstance(payload, dict):
            usage = payload
    return "".join(parts), usage


async def _run_case(case: EvalCase, level: str) -> CaseResult:
    """按层级跑单题；某一层失败只记错误，不影响其它层。"""
    if level == "agent":
        try:
            return await agent_eval.evaluate(case)
        except Exception as exc:  # noqa: BLE001 - 单题失败记错误，继续跑剩下的题
            return CaseResult(
                question=case.question, agent_ok=False, tokens=None, error=f"agent: {exc}"
            )
    result = CaseResult(question=case.question)
    steps = {
        "route": lambda: _eval_route(case),
        "retrieval": lambda: _eval_retrieval(case),
        "answer": lambda: _eval_answer(case),
        "multihop": lambda: _eval_multihop(case),
    }
    for name, step in steps.items():
        # 多跳计划只在显式 --level multihop 跑；all 保持原来的三层语义
        if name == "multihop" and level != "multihop":
            continue
        if level not in (name, "all"):
            continue
        # 没有期望的层不跑；stub 模型下路由与回答没有评测意义，跳过而不是算成失败
        if name == "route" and (case.route is None or not llm_ready()):
            continue
        if name == "answer" and not llm_ready():
            continue
        if name == "multihop" and not llm_ready():
            continue
        try:
            part = await step()
        except Exception as exc:  # noqa: BLE001 - 单题失败记错误，继续跑剩下的题
            result.error = f"{name}: {exc}"
            continue
        _merge(result, part)
    return result


def _merge(target: CaseResult, part: CaseResult) -> None:
    for name in (
        "route_expected",
        "route_actual",
        "route_ok",
        "recall",
        "coverage",
        "plan_ok",
        "hops",
        "answer_ok",
        "citations_ok",
        "abstain_ok",
    ):
        value = getattr(part, name)
        if value is not None:
            setattr(target, name, value)
    target.latency_ms += part.latency_ms
    target.tokens = (target.tokens or 0) + (part.tokens or 0)


async def run(
    cases: list[EvalCase], level: str, *, fixture_dir: Path | None = None
) -> list[CaseResult]:
    results: list[CaseResult] = []
    try:
        if fixture_dir is not None:
            cases = await agent_eval.scope_fixtures(cases, fixture_dir)
        for case in cases:
            results.append(await _run_case(case, level))
    finally:
        await providers.close_client()
        await observability.shutdown()
    return results


def _threshold_failed(summary: dict, args: argparse.Namespace) -> bool:
    checks = (
        (args.min_route, summary["route"], "accuracy"),
        (args.min_plan, summary["plan"], "accuracy"),
        (args.min_recall, summary["retrieval"], "mean_recall"),
        (args.min_answer, summary["answer"], "accuracy"),
        (args.min_abstain, summary["abstain"], "accuracy"),
        (args.min_agent, summary["agent"], "accuracy"),
    )
    for limit, block, key in checks:
        if limit is not None and block and block.get(key) is not None and block[key] < limit:
            return True
    return False


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="离线评测路由、检索与回答")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--level", choices=LEVELS, default="all")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题，0 表示全部")
    parser.add_argument("--out-dir", type=Path, default=Path("var/eval"))
    parser.add_argument("--min-route", type=float, default=None, help="路由准确率下限")
    parser.add_argument("--min-plan", type=float, default=None, help="多跳计划通过率下限")
    parser.add_argument("--min-recall", type=float, default=None, help="检索 recall 下限")
    parser.add_argument("--min-answer", type=float, default=None, help="回答正确率下限")
    parser.add_argument("--min-abstain", type=float, default=None, help="拒答正确率下限")
    parser.add_argument("--min-agent", type=float, default=None, help="端到端任务通过率下限")
    parser.add_argument("--redact", action="store_true", help="报告中的题目/错误做 PII 脱敏")
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("--limit 不能为负")
    if args.min_agent is not None and args.level != "agent":
        parser.error("--min-agent 只用于 --level agent")
    if args.min_agent is not None and not 0 <= args.min_agent <= 1:
        parser.error("--min-agent 必须在 0 到 1 之间")
    if args.dataset is None:
        args.dataset = AGENT_DATASET if args.level == "agent" else DEFAULT_DATASET
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.level == "agent" and not llm_ready():
        print("Agent 评测需要真实模型和 DEEPSEEK_API_KEY")
        return 2

    try:
        cases = load_cases(args.dataset)
    except (OSError, ValueError) as exc:
        detail = str(exc)
        if args.redact:
            detail = detail.replace(str(args.dataset), args.dataset.name)
        print(f"数据集读取失败：{detail}")
        return 2
    if args.limit > 0:
        cases = cases[: args.limit]
    if not cases:
        print("数据集为空")
        return 2
    if args.level in ("route", "answer", "all") and not llm_ready():
        print("路由/回答评测已跳过：LLM_PROVIDER=stub 或缺少 DEEPSEEK_API_KEY")

    fixture_dir = None
    if args.level == "agent" and args.dataset.resolve() == AGENT_DATASET:
        fixture_dir = AGENT_DATASET.parent / "fixtures" / "dataset"
    try:
        results = asyncio.run(run(cases, args.level, fixture_dir=fixture_dir))
    except ValueError as exc:
        print(f"评测无法启动：{exc}")
        return 2
    summary = aggregate(results)
    text = render(results, summary, args.dataset, args.level, redact=args.redact)
    path = write_report(text, summary, results, args.out_dir, redact=args.redact)
    print(text)
    print(f"报告已写入 {path.name if args.redact else path}")
    failed = _threshold_failed(summary, args) or (args.level == "agent" and summary["errors"])
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

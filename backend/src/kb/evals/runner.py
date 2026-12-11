"""离线评测入口：路由、检索、回答、多跳计划四层，规则判定。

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
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from kb import observability, providers
from kb.chat import intent as intent_service
from kb.chat.tools import Citations, format_hits
from kb.chat.utils import evidence_messages, mode_hint, system_prompt
from kb.common.config import settings
from kb.common.pii import redact_text
from kb.evals.metrics import (
    CaseResult,
    aggregate,
    answer_check,
    doc_recall,
    keyword_coverage,
)
from kb.retrieval.retrieval import search_knowledge

ROUTES = {"chat", "kb", "web"}
LEVELS = ("route", "retrieval", "answer", "multihop", "all")
DEFAULT_DATASET = Path(__file__).resolve().parents[3] / "evals" / "dataset.jsonl"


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

    @classmethod
    def parse(cls, row: dict, line: int) -> EvalCase:
        question = row.get("question")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"第 {line} 行缺少 question")
        route = row.get("route")
        if route is not None and route not in ROUTES:
            raise ValueError(f"第 {line} 行 route 非法：{route}")
        return cls(
            question=question.strip(),
            route=route,
            expect_docs=_str_list(row, "expect_docs", line),
            must_include=_str_list(row, "must_include", line),
            must_not_include=_str_list(row, "must_not_include", line),
            doc_ids=_optional_str_list(row, "doc_ids", line),
            evidence=_optional_str_list(row, "evidence", line),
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
    if not case.must_include and not case.must_not_include:
        return CaseResult(question=case.question)
    started = time.perf_counter()
    evidence = await _case_evidence(case)
    answer, usage = await _answer_once(case.question, evidence)
    return CaseResult(
        question=case.question,
        answer_ok=answer_check(case.must_include, case.must_not_include, answer),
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


async def _case_evidence(case: EvalCase) -> str:
    if case.evidence is not None:
        return "\n\n".join(case.evidence)
    outcome = await search_knowledge(
        case.question, case.doc_ids, limit=settings.retrieval_context_k
    )
    return format_hits(outcome.hits, Citations())


async def _answer_once(question: str, evidence: str) -> tuple[str, dict]:
    """固定温度 0 生成一次回答；返回正文与 usage。"""
    parts: list[str] = []
    usage: dict = {}
    messages: list[dict] = [
        {"role": "system", "content": system_prompt()},
        {"role": "system", "content": mode_hint("kb")},
    ]
    messages.extend(evidence_messages(question, evidence))
    async for kind, payload in providers.stream_chat_with_tools(messages, temperature=0):
        if kind == "content":
            parts.append(str(payload))
        elif kind == "usage" and isinstance(payload, dict):
            usage = payload
    return "".join(parts), usage


async def _run_case(case: EvalCase, level: str) -> CaseResult:
    """按层级跑单题；某一层失败只记错误，不影响其它层。"""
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
    ):
        value = getattr(part, name)
        if value is not None:
            setattr(target, name, value)
    target.latency_ms += part.latency_ms
    target.tokens += part.tokens


async def run(cases: list[EvalCase], level: str) -> list[CaseResult]:
    results: list[CaseResult] = []
    try:
        for case in cases:
            results.append(await _run_case(case, level))
    finally:
        await providers.close_client()
        await observability.shutdown()
    return results


def render(
    results: list[CaseResult], summary: dict, dataset: Path, level: str, *, redact: bool = False
) -> str:
    """markdown 报告：先汇总，再逐题明细。"""
    lines = _header(dataset, level, redact=redact)
    lines.extend(_summary_section(summary))
    lines.extend(_detail_section(results, redact=redact))
    return "\n".join(lines) + "\n"


def _header(dataset: Path, level: str, *, redact: bool = False) -> list[str]:
    name = dataset.name if redact else str(dataset)
    return [
        "# 评测报告",
        "",
        f"- 数据集：`{name}`",
        f"- 层级：{level}",
        f"- 时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        "",
        "## 汇总",
        "",
    ]


def _summary_section(summary: dict) -> list[str]:
    lines = [
        f"- 题目：{summary['cases']}，失败：{summary['errors']}，总 token：{summary['tokens']}",
    ]
    lines.extend(_summary_line("路由准确率", summary["route"], "accuracy"))
    lines.extend(_summary_line("检索 recall", summary["retrieval"], "mean_recall"))
    lines.extend(_summary_line("检索 coverage", summary["retrieval"], "mean_coverage"))
    lines.extend(_summary_line("多跳计划", summary["plan"], "accuracy"))
    if summary["plan"] and summary["plan"].get("mean_hops") is not None:
        lines.append(f"- 平均子问题数：{summary['plan']['mean_hops']}")
    lines.extend(_summary_line("回答正确率", summary["answer"], "accuracy"))
    if summary["latency_ms"]:
        lines.append(f"- 延迟 p50：{summary['latency_ms']['p50']} ms")
    return lines


def _detail_section(results: list[CaseResult], *, redact: bool = False) -> list[str]:
    lines = [
        "",
        "## 明细",
        "",
        "| 问题 | 路由 | 多跳 | recall | coverage | 回答 | 耗时 ms | 错误 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines.extend(_row(item, redact=redact) for item in results)
    return lines


def _row(item: CaseResult, *, redact: bool = False) -> str:
    question = redact_text(item.question) if redact else item.question
    error = redact_text(item.error) if redact and item.error else item.error
    return (
        "| {question} | {route} | {plan} | {recall} | {coverage} | {answer} | {latency} | {error} |"
    ).format(
        question=question,
        route=_show(item.route_actual, item.route_ok),
        plan=_show_plan(item.plan_ok, item.hops),
        recall=_ratio(item.recall),
        coverage=_ratio(item.coverage),
        answer=_show_bool(item.answer_ok),
        latency=item.latency_ms or "—",
        error=error or "—",
    )


def _summary_line(label: str, block: dict | None, key: str) -> list[str]:
    if not block or block.get(key) is None:
        return [f"- {label}：跳过（没有对应期望）"]
    total = block["total"]
    if key == "accuracy":
        return [f"- {label}：{block['correct']}/{total}（{block[key]:.1%}）"]
    return [f"- {label}：{block[key]:.1%}（{total} 题）"]


def _ratio(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _show(actual: str | None, ok: bool | None) -> str:
    if actual is None:
        return "—"
    return f"{actual}{'' if ok is None else ('✓' if ok else '✗')}"


def _show_bool(value: bool | None) -> str:
    return "—" if value is None else ("✓" if value else "✗")


def _show_plan(ok: bool | None, hops: int | None) -> str:
    if ok is None:
        return "—"
    return f"{hops or 0}跳{'✓' if ok else '✗'}"


def write_report(text: str, payload: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"eval-{stamp}.md"
    path.write_text(text, encoding="utf-8")
    (out_dir / f"eval-{stamp}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def _threshold_failed(summary: dict, args: argparse.Namespace) -> bool:
    checks = (
        (args.min_route, summary["route"], "accuracy"),
        (args.min_plan, summary["plan"], "accuracy"),
        (args.min_recall, summary["retrieval"], "mean_recall"),
        (args.min_answer, summary["answer"], "accuracy"),
    )
    for limit, block, key in checks:
        if limit is not None and block and block.get(key) is not None and block[key] < limit:
            return True
    return False


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="离线评测路由、检索与回答")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--level", choices=LEVELS, default="all")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题，0 表示全部")
    parser.add_argument("--out-dir", type=Path, default=Path("var/eval"))
    parser.add_argument("--min-route", type=float, default=None, help="路由准确率下限")
    parser.add_argument("--min-plan", type=float, default=None, help="多跳计划通过率下限")
    parser.add_argument("--min-recall", type=float, default=None, help="检索 recall 下限")
    parser.add_argument("--min-answer", type=float, default=None, help="回答正确率下限")
    parser.add_argument("--redact", action="store_true", help="报告中的题目/错误做 PII 脱敏")
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("--limit 不能为负")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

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

    results = asyncio.run(run(cases, args.level))
    summary = aggregate(results)
    text = render(results, summary, args.dataset, args.level, redact=args.redact)
    payload_results = [asdict(item) for item in results]
    if args.redact:
        for item in payload_results:
            item["question"] = redact_text(item["question"])
            if item["error"]:
                item["error"] = redact_text(item["error"])
    path = write_report(
        text,
        {"summary": summary, "results": payload_results},
        args.out_dir,
    )
    print(text)
    print(f"报告已写入 {path.name if args.redact else path}")
    return 1 if _threshold_failed(summary, args) else 0


if __name__ == "__main__":
    raise SystemExit(main())

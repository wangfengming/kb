"""评测报告：markdown 汇总与逐题明细，以及落盘。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from kb.common.pii import redact_text
from kb.evals.metrics import CaseResult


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
    lines.extend(_summary_line("引用合规率", summary["citations"], "accuracy"))
    lines.extend(_summary_line("拒答正确率", summary["abstain"], "accuracy"))
    if summary["latency_ms"]:
        lines.append(f"- 延迟 p50：{summary['latency_ms']['p50']} ms")
    return lines


def _detail_section(results: list[CaseResult], *, redact: bool = False) -> list[str]:
    lines = [
        "",
        "## 明细",
        "",
        "| 问题 | 路由 | 多跳 | recall | coverage | 回答 | 引用 | 拒答 | 耗时 ms | 错误 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    lines.extend(_row(item, redact=redact) for item in results)
    return lines


def _row(item: CaseResult, *, redact: bool = False) -> str:
    question = redact_text(item.question) if redact else item.question
    error = redact_text(item.error) if redact and item.error else item.error
    row = (
        "| {question} | {route} | {plan} | {recall} | {coverage} "
        "| {answer} | {citations} | {abstain} | {latency} | {error} |"
    )
    return row.format(
        question=question,
        route=_show(item.route_actual, item.route_ok),
        plan=_show_plan(item.plan_ok, item.hops),
        recall=_ratio(item.recall),
        coverage=_ratio(item.coverage),
        answer=_show_bool(item.answer_ok),
        citations=_show_bool(item.citations_ok),
        abstain=_show_bool(item.abstain_ok),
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

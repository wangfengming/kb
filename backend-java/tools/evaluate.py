"""调用 Java 评测进程，用 Python 版同一份题集、评分和报告实现评测。"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from kb.evals.agent import TurnEvents, _fixture_hashes, _score, validate_agent_case
from kb.evals.metrics import (
    CaseResult,
    abstain_check,
    aggregate,
    answer_check,
    doc_recall,
    keyword_coverage,
)
from kb.evals.report import render, write_report
from kb.evals.runner import (
    AGENT_DATASET,
    DEFAULT_DATASET,
    LEVELS,
    EvalCase,
    _citations_ok,
    _merge,
    _threshold_failed,
    load_cases,
)

JAVA_DIR = Path(__file__).resolve().parents[1]
DEFAULT_JAR = JAVA_DIR / "service/target/kb-service-0.1.0-SNAPSHOT.jar"


def parse_args() -> argparse.Namespace:
    """提供与 Python 评测相同的层级与门槛。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar", type=Path, default=DEFAULT_JAR)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--level", choices=LEVELS, default="all")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--out-dir", type=Path, default=JAVA_DIR / "var/eval")
    parser.add_argument("--redact", action="store_true")
    for metric in ("route", "plan", "recall", "answer", "abstain", "agent"):
        parser.add_argument(f"--min-{metric}", type=float)
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit 不能为负")
    for metric in ("route", "plan", "recall", "answer", "abstain", "agent"):
        threshold = getattr(args, f"min_{metric}")
        if threshold is not None and not 0 <= threshold <= 1:
            parser.error(f"--min-{metric} 必须在 0 到 1 之间")
    if args.level != "agent" and args.min_agent is not None:
        parser.error("--min-agent 只用于 --level agent")
    args.dataset = args.dataset or (
        AGENT_DATASET if args.level == "agent" else DEFAULT_DATASET
    )
    return args


def operations(case: EvalCase, level: str) -> list[str]:
    """根据题目断言选择要实际调用的 Java 能力。"""
    if level == "agent":
        validate_agent_case(case)
        return ["agent"]
    available = {
        "route": case.route is not None,
        "retrieval": case.evidence is None
        and bool(case.expect_docs or case.must_include),
        "answer": bool(
            case.must_include or case.must_not_include or case.expect_abstain
        ),
        "multihop": level == "multihop",
    }
    return [
        key for key, needed in available.items() if needed and level in (key, "all")
    ]


def tasks_for(cases: list[EvalCase], level: str) -> list[tuple[int, str]]:
    """保留数据集与题内评测顺序，结果按原题汇总。"""
    return [
        (index, operation)
        for index, case in enumerate(cases)
        for operation in operations(case, level)
    ]


def request_lines(
    args: argparse.Namespace, cases: list[EvalCase], tasks: list[tuple[int, str]]
) -> list[str]:
    """默认 Agent 数据集按文件内容哈希限定固定语料。"""
    header = (
        {"fixtures": _fixture_hashes(AGENT_DATASET.parent / "fixtures/dataset")}
        if args.level == "agent" and args.dataset.resolve() == AGENT_DATASET.resolve()
        else {}
    )
    rows = [header]
    for index, operation in tasks:
        case = cases[index]
        rows.append(
            {
                "operation": operation,
                "question": case.question,
                "doc_ids": case.doc_ids,
                "evidence": case.evidence,
            }
        )
    return [json.dumps(row, ensure_ascii=False) for row in rows]


def read_responses(
    args: argparse.Namespace, lines: list[str]
) -> tuple[bool, list[dict[str, Any]]]:
    """使用独立 Spring 进程，标准输出只在启动失败时用于本地诊断。"""
    with TemporaryDirectory(prefix="kb-java-eval-") as directory:
        temp = Path(directory)
        request = temp / "requests.jsonl"
        result = temp / "measurements.jsonl"
        request.write_text("\n".join(lines) + "\n", encoding="utf-8")
        command = [
            "java",
            "-jar",
            str(args.jar.resolve()),
            "--spring.profiles.active=eval",
            f"--kb.eval.request={request}",
            f"--kb.eval.result={result}",
        ]
        process = subprocess.run(
            command,
            cwd=JAVA_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            check=False,
        )
        if process.returncode:
            detail = f"退出码 {process.returncode}" if args.redact else process.stdout
            raise RuntimeError("Java 评测进程启动失败，" + detail)
        header, *rows = [
            json.loads(line) for line in result.read_text(encoding="utf-8").splitlines()
        ]
        return header["real_model"], rows


def score_once(
    case: EvalCase, operation: str, value: dict[str, Any], elapsed: int
) -> CaseResult:
    """以 Python 同一套关键词、引用及拒答判据评分。"""
    if operation == "agent":
        return _score(case, TurnEvents(**value), elapsed)
    score = CaseResult(
        question=case.question, latency_ms=elapsed, tokens=value.get("tokens", 0)
    )
    if operation == "route":
        score.route_expected = case.route
        score.route_actual = value["route"]
        score.route_ok = score.route_actual == score.route_expected
    elif operation in ("retrieval", "multihop"):
        if operation == "multihop":
            score.hops = value["hops"]
            score.plan_ok = score.hops >= 2
            if not score.plan_ok:
                return score
        score.recall = doc_recall(case.expect_docs, value["docs"])
        score.coverage = keyword_coverage(case.must_include, value["texts"])
    else:
        answer = value["content"]
        score.answer_ok = answer_check(case.must_include, case.must_not_include, answer)
        score.citations_ok = _citations_ok(
            answer, value["source_count"], require_citation=not case.expect_abstain
        )
        score.abstain_ok = abstain_check(answer) if case.expect_abstain else None
    return score


def score_all(
    cases: list[EvalCase], tasks: list[tuple[int, str]], rows: list[dict[str, Any]]
) -> tuple[list[CaseResult], Counter[str]]:
    """单步失败记入该题，继续计算其余题及其他层。"""
    results = [CaseResult(question=case.question) for case in cases]
    skipped: Counter[str] = Counter()
    for (index, operation), row in zip(tasks, rows, strict=True):
        target = results[index]
        if "error" in row:
            target.error = f"{operation}: {row['error']}"
            if operation == "agent":
                target.agent_ok = False
                target.tokens = None
            continue
        value = row["value"]
        if value.get("skipped"):
            skipped[operation] += 1
            continue
        part = score_once(cases[index], operation, value, row["latency_ms"])
        if operation == "agent":
            results[index] = part
        else:
            _merge(target, part)
    return results, skipped


def main() -> int:
    """写出与 Python 评测相同结构的报告与结果。"""
    args = parse_args()
    try:
        cases = load_cases(args.dataset)
        if args.limit:
            cases = cases[: args.limit]
        if not cases:
            raise ValueError("数据集为空")
        tasks = tasks_for(cases, args.level)
        real_model, rows = read_responses(args, request_lines(args, cases, tasks))
        if not real_model and args.level == "agent":
            raise ValueError("Agent 评测需要真实模型和 DEEPSEEK_API_KEY")
        results, skipped = score_all(cases, tasks, rows)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"评测无法启动，{error}")
        return 2
    if skipped:
        print(
            "缺少真实模型，跳过 "
            + "、".join(f"{name} {count} 项" for name, count in skipped.items())
        )
    summary = aggregate(results)
    text = render(results, summary, args.dataset, args.level, redact=args.redact)
    path = write_report(text, summary, results, args.out_dir, redact=args.redact)
    print(text)
    print(f"报告已写入 {path.name if args.redact else path}")
    return int(bool(_threshold_failed(summary, args) or summary["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())

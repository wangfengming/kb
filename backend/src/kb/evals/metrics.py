"""评测指标：纯函数，报告与单测共用。

判定一律用字面规则，不调用 LLM 打分：先保证可复现、零成本，再谈开放式评价。
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass


@dataclass
class CaseResult:
    """单题结果；没有对应期望的指标保持 None，汇总时跳过。"""

    question: str
    route_expected: str | None = None
    route_actual: str | None = None
    route_ok: bool | None = None
    recall: float | None = None
    coverage: float | None = None
    plan_ok: bool | None = None
    hops: int | None = None
    answer_ok: bool | None = None
    citations_ok: bool | None = None
    latency_ms: int = 0
    tokens: int = 0
    error: str | None = None


def normalize_name(name: str) -> str:
    """文档名对比时忽略书名号与空白，其余保持原样。"""
    return "".join(name.split()).strip("《》")


def doc_recall(expected: list[str], found: list[str]) -> float | None:
    """期望文档有多少出现在召回里；双向子串匹配，容忍“制度”与“差旅制度”。"""
    if not expected:
        return None
    normalized = [normalize_name(name) for name in found if normalize_name(name)]
    hits = 0
    for name in expected:
        needle = normalize_name(name)
        if needle and any(needle in item or item in needle for item in normalized):
            hits += 1
    return hits / len(expected)


def keyword_coverage(expected: list[str], texts: list[str]) -> float | None:
    """必须包含的要点有多少出现在证据或回答里。"""
    if not expected:
        return None
    haystack = "\n".join(texts)
    hits = sum(1 for needle in expected if needle and needle in haystack)
    return hits / len(expected)


def answer_check(must_include: list[str], must_not_include: list[str], answer: str) -> bool | None:
    """回答同时满足“必须出现”和“不得出现”才算通过；没有期望时返回 None。"""
    if not must_include and not must_not_include:
        return None
    if any(needle and needle not in answer for needle in must_include):
        return False
    return not any(needle and needle in answer for needle in must_not_include)


def aggregate(results: list[CaseResult]) -> dict:
    """汇总各层通过率与耗时；样本为 0 的层返回 None，避免 0/0 冒充 0%。"""
    return {
        "cases": len(results),
        "errors": sum(1 for item in results if item.error),
        "route": _route_block(results),
        "retrieval": _retrieval_block(results),
        "plan": _plan_block(results),
        "answer": _answer_block(results),
        "citations": _citations_block(results),
        "latency_ms": _latency_block(results),
        "tokens": sum(item.tokens for item in results),
    }


def _route_block(results: list[CaseResult]) -> dict | None:
    routes = [item for item in results if item.route_ok is not None]
    if not routes:
        return None
    correct = sum(1 for item in routes if item.route_ok)
    return {"total": len(routes), "correct": correct, "accuracy": round(correct / len(routes), 4)}


def _retrieval_block(results: list[CaseResult]) -> dict | None:
    """recall 与 coverage 各自计数：只配了 must_include 的题也要能汇总。"""
    recalls = [item.recall for item in results if item.recall is not None]
    coverages = [item.coverage for item in results if item.coverage is not None]
    if not recalls and not coverages:
        return None
    return {
        "total": max(len(recalls), len(coverages)),
        "mean_recall": round(statistics.fmean(recalls), 4) if recalls else None,
        "mean_coverage": round(statistics.fmean(coverages), 4) if coverages else None,
    }


def _answer_block(results: list[CaseResult]) -> dict | None:
    answers = [item for item in results if item.answer_ok is not None]
    if not answers:
        return None
    correct = sum(1 for item in answers if item.answer_ok)
    return {
        "total": len(answers),
        "correct": correct,
        "accuracy": round(correct / len(answers), 4),
    }


def _citations_block(results: list[CaseResult]) -> dict | None:
    """引用合规率：编号必须来自本轮证据，有证据就要标注。"""
    judged = [item for item in results if item.citations_ok is not None]
    if not judged:
        return None
    correct = sum(1 for item in judged if item.citations_ok)
    return {
        "total": len(judged),
        "correct": correct,
        "accuracy": round(correct / len(judged), 4),
    }


def _plan_block(results: list[CaseResult]) -> dict | None:
    plans = [item for item in results if item.plan_ok is not None]
    if not plans:
        return None
    correct = sum(1 for item in plans if item.plan_ok)
    hops = [item.hops for item in plans if item.plan_ok and item.hops is not None]
    return {
        "total": len(plans),
        "correct": correct,
        "accuracy": round(correct / len(plans), 4),
        "mean_hops": round(statistics.fmean(hops), 2) if hops else None,
    }


def _latency_block(results: list[CaseResult]) -> dict | None:
    latencies = [item.latency_ms for item in results if item.latency_ms > 0]
    return {"p50": int(statistics.median(latencies))} if latencies else None

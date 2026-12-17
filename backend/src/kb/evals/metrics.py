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
    abstain_ok: bool | None = None
    latency_ms: int = 0
    tokens: int | None = 0
    error: str | None = None
    agent_ok: bool | None = None
    evidence_ok: bool | None = None
    first_token_ms: int | None = None
    tool_calls: int | None = None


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


# 拒答没有唯一措辞，只认“没有依据”这一语义的常见说法；
# 具体编造内容仍由 must_not_include 单独拦，两者不合并。
ABSTAIN_MARKERS = (
    "资料不足",
    "证据不足",
    "无法回答",
    "无法确定",
    "不确定",
    "没有找到",
    "未找到",
    "查不到",
    "没有提及",
    "未提及",
    "没有提到",
    "未提到",
    "没有关于",
    "没有相关",
    "没有记录",
    "没有说明",
    "未说明",
    "不包含",
    "未包含",
)


def abstain_check(answer: str) -> bool:
    """库里没有答案时，回答必须明确表示没有依据，而不是给出看似合理的编造。"""
    return any(marker in answer for marker in ABSTAIN_MARKERS)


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
        "abstain": _abstain_block(results),
        "agent": _agent_block(results),
        "latency_ms": _latency_block(results),
        "tokens": sum(item.tokens or 0 for item in results),
    }


def _agent_block(results: list[CaseResult]) -> dict | None:
    judged = [item for item in results if item.agent_ok is not None]
    if not judged:
        return None
    first_tokens = [item.first_token_ms for item in judged if item.first_token_ms is not None]
    evidence = [item.evidence_ok for item in judged if item.evidence_ok is not None]
    calls = [item.tool_calls for item in judged if item.tool_calls is not None]
    correct = sum(item.agent_ok is True for item in judged)
    return {
        "total": len(judged),
        "correct": correct,
        "accuracy": round(correct / len(judged), 4),
        "evidence_total": len(evidence),
        "evidence_correct": sum(evidence),
        "first_token_p50_ms": statistics.median(first_tokens) if first_tokens else None,
        "mean_tool_calls": round(statistics.fmean(calls), 2) if calls else None,
        "usage_total": sum(item.tokens is not None for item in judged),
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


def _abstain_block(results: list[CaseResult]) -> dict | None:
    """拒答正确率：只统计显式标了「库里没有」的题，与回答正确率分开看。"""
    judged = [item for item in results if item.abstain_ok is not None]
    if not judged:
        return None
    correct = sum(1 for item in judged if item.abstain_ok)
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

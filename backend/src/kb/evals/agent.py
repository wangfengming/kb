"""从真实问答事件采集一轮回答，在评测结束后删除临时会话。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from kb.chat.db import conversations as conversations_db
from kb.chat.generation import citation_check
from kb.chat.service import chat, conversations
from kb.chat.utils import ChatEvent, ChatRequest, elapsed_ms
from kb.common.utils.parsing import SUPPORTED_SUFFIX
from kb.common.utils.storage import storage
from kb.documents import db as documents_db
from kb.evals.metrics import CaseResult, abstain_check, answer_check, doc_recall, keyword_coverage

if TYPE_CHECKING:
    from kb.evals.runner import EvalCase


@dataclass
class TurnEvents:
    """保留最终快照，工具前被撤回的文字不计入答案首字。"""

    content: str = ""
    route: str | None = None
    sources: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    first_token_ms: int | None = None
    tokens: int | None = None
    error: str | None = None


async def scope_fixtures(cases: list[EvalCase], directory: Path) -> list[EvalCase]:
    """按原文件内容定位固定语料，同名的其他文档不会进入默认评测。"""
    fixture_hashes = await asyncio.to_thread(_fixture_hashes, directory)
    rows = await documents_db.list_ready_by_hashes(list(fixture_hashes))
    scope = [str(row.id) for row in rows if fixture_hashes.get(row.content_hash) == row.name]
    if len(scope) != len(fixture_hashes) or not scope:
        raise ValueError("Agent 评测语料尚未全部就绪，请先导入 evals/fixtures/dataset")
    return [
        replace(
            case,
            doc_ids=scope
            if case.doc_ids is None
            else [doc for doc in scope if doc in case.doc_ids],
        )
        for case in cases
    ]


def _fixture_hashes(directory: Path) -> dict[str, str]:
    return {
        storage.digest(path): path.name
        for path in sorted(directory.iterdir())
        if path.is_file()
        and not path.name.startswith(".")
        and path.suffix.lower() in SUPPORTED_SUFFIX
    }


def validate_agent_case(case: EvalCase) -> None:
    """确保题目使用知识库证据，并包含至少一个可判断的断言。"""
    if case.evidence is not None:
        raise ValueError("Agent 评测从知识库取证据，请先导入语料，勿使用内联 evidence")
    if not case.expect_abstain and not any(
        term.strip()
        for terms in (
            case.must_include,
            case.must_not_include,
            case.expect_docs,
            case.evidence_terms,
        )
        for term in terms
    ):
        raise ValueError("Agent 评测题至少需要一项回答、引用或拒答断言")


async def evaluate(case: EvalCase) -> CaseResult:
    """在独立会话中禁用联网，复用服务的意图识别、检索和生成路径。"""
    validate_agent_case(case)
    conv_id, _ = await conversations_db.ensure_conversation(None)
    try:
        started = time.perf_counter()
        request = ChatRequest(case.question, conv_id, case.doc_ids)
        events = await _collect(request, started)
        return _score(case, events, elapsed_ms(started))
    finally:
        await conversations.delete_conversation(conv_id)


async def _collect(request: ChatRequest, started: float) -> TurnEvents:
    result = TurnEvents()
    async with aclosing(chat.stream_reply(request, is_evaluation=True)) as events:
        await _read_events(events, result, started)
    if not result.content.strip():
        result.error = result.error or "问答没有返回完整正文"
    return result


async def _read_events(
    events: AsyncIterator[ChatEvent], result: TurnEvents, started: float
) -> None:
    async for event in events:
        payload = event.payload
        if event.kind == "meta":
            result.route = payload["route"]
            result.sources = payload["sources"]
        elif event.kind == "trace":
            result.steps = payload["steps"]
        elif event.kind == "retract":
            result.first_token_ms = None
        elif event.kind == "token" and payload["text"].strip() and result.first_token_ms is None:
            result.first_token_ms = elapsed_ms(started)
        elif event.kind == "usage":
            cumulative = payload["cumulative"]
            result.tokens = (cumulative["input_tokens"] + cumulative["output_tokens"]) or None
        elif event.kind == "done":
            result.content = payload["content"]
        elif event.kind == "error":
            result.error = payload["message"]


def _score(case: EvalCase, turn: TurnEvents, duration_ms: int) -> CaseResult:
    report = citation_check.check_answer(turn.content, len(turn.sources))
    cited = [turn.sources[index - 1] for index in report.used]
    citations_ok = None
    if report.unknown or ((case.expect_docs or case.evidence_terms) and not case.expect_abstain):
        citations_ok = bool(cited) and not report.unknown
    evidence_ok = _check_evidence(case, cited)
    answer_ok = answer_check(case.must_include, case.must_not_include, turn.content)
    abstain_ok = abstain_check(turn.content) if case.expect_abstain else None
    route_ok = turn.route == case.route if case.route else None
    checks = (route_ok, answer_ok, abstain_ok, citations_ok, evidence_ok)
    return CaseResult(
        question=case.question,
        route_expected=case.route,
        route_actual=turn.route,
        route_ok=route_ok,
        answer_ok=answer_ok,
        abstain_ok=abstain_ok,
        citations_ok=citations_ok,
        latency_ms=duration_ms,
        tokens=turn.tokens,
        error=turn.error,
        agent_ok=turn.error is None and all(check is not False for check in checks),
        evidence_ok=evidence_ok,
        first_token_ms=turn.first_token_ms if turn.error is None else None,
        tool_calls=sum(
            step["kind"] == "tool" and step.get("name") != "compact_history" for step in turn.steps
        ),
    )


def _check_evidence(case: EvalCase, cited: list[dict]) -> bool | None:
    """用标注的事实锚点检查引用原文，筛掉来自其他文档的同词命中。"""
    if not case.expect_docs and not case.evidence_terms:
        return None
    snippets = [
        str(source.get("snippet") or "")
        for source in cited
        if not case.expect_docs or doc_recall(case.expect_docs, [str(source.get("doc_name", ""))])
    ]
    return bool(snippets) and (
        not case.evidence_terms or keyword_coverage(case.evidence_terms, snippets) == 1.0
    )

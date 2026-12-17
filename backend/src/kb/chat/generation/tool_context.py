"""工具证据只有完整交给模型后才纳入本轮引用和检索流水。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from langchain_core.tools import BaseTool

from kb.chat.generation import tools
from kb.chat.generation.context import fit_text
from kb.chat.utils import estimate_tokens
from kb.common.config import settings

if TYPE_CHECKING:
    from kb.chat.generation.agent import Turn

OMITTED = "上下文预算不足，工具正文未展示"


@dataclass
class _Checkpoint:
    references: int
    facts: int
    shown: set[int]
    queries: set[tuple[str, ...]]

    @classmethod
    def take(cls, turn: Turn) -> _Checkpoint:
        return cls(
            len(turn.citations.items),
            len(turn.ledger.facts),
            turn.memo.shown_hits.copy(),
            set(turn.memo.results),
        )

    def restore(self, turn: Turn) -> None:
        turn.citations.rewind(self.references)
        del turn.ledger.facts[self.facts :]
        turn.memo.shown_hits.intersection_update(self.shown)
        for key in turn.memo.results.keys() - self.queries:
            del turn.memo.results[key]


def remaining_tokens(messages: list[dict]) -> int:
    """按消息正文估算工具剩余空间，为最终回答保留输出预算。"""
    used = sum(estimate_tokens(str(item.get("content") or "")) for item in messages)
    used += sum(
        estimate_tokens(json.dumps(item["tools"], ensure_ascii=False))
        for item in messages
        if item.get("type") == "tool_search_output"
    )
    return settings.context_hard_ceiling_tokens - used - settings.context_target_tokens


async def run(
    turn: Turn, tool: BaseTool | None, args: str, call_id: str, budget: int
) -> tools.ToolOutcome:
    """正文未交付时回退引用和检索缓存，后续工具仍可取回证据。"""
    if budget <= 0:
        return tools.ToolOutcome("", OMITTED, is_success=False)
    checkpoint = _Checkpoint.take(turn)
    try:
        outcome = await tools.run(tool, args, call_id)
    except asyncio.CancelledError:
        checkpoint.restore(turn)
        raise
    if not outcome.is_success:
        checkpoint.restore(turn)
    fitted = fit_text(outcome.text, budget)
    if fitted == outcome.text:
        return outcome
    has_evidence = len(turn.citations.items) > checkpoint.references or (
        turn.memo.shown_hits != checkpoint.shown
    )
    checkpoint.restore(turn)
    # 不能把只剩编号或截断半句的证据标为已展示。
    if has_evidence:
        fitted = fit_text(OMITTED, budget)
    return tools.ToolOutcome(fitted, OMITTED, is_success=False)

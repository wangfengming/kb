"""上下文预算与滚动摘要：自动压缩的触发判断、摘要生成和本地兜底。"""

from __future__ import annotations

import logging

from kb import providers
from kb.chat.db import conversations as conversations_db
from kb.chat.db import messages as db
from kb.chat.utils import SUMMARY_PROMPT, estimate_tokens
from kb.common.config import settings

log = logging.getLogger(__name__)


def history_token_budget(summary: str) -> int:
    """历史预算只随摘要变化：证据多少不再移动历史窗口，前缀缓存才稳定。"""
    budget = settings.context_high_watermark_tokens - estimate_tokens(summary) - 500
    return max(800, budget)


async def maybe_summarize(
    conv_id: str, summary: str, upto: int, memory_text: str
) -> tuple[str, int]:
    """未摘要历史达到 token 高水位时生成滚动摘要；失败保留旧摘要。

    memory_text（记忆块渲染出来的那段）与摘要一样压缩不掉，但确实占上下文，所以计入触发判断——
    界面上的「距下次压缩」才和这里同口径。
    """
    rows = await db.load_retained_messages(conv_id, upto)
    keep_recent = settings.summary_raw_tail_turns * 2
    # 最近几轮保留原文：摘要只压更早的部分，但水位判断看完整上下文
    # 写成 len - keep_recent 而不是 rows[:-keep_recent]：后者在 keep_recent=0 时是 rows[:0]
    source = rows[: len(rows) - keep_recent] if len(rows) > keep_recent else []
    if not source:
        return summary, upto
    projected = (
        estimate_tokens(summary)
        + estimate_tokens(memory_text)
        + sum(estimate_tokens(str(row.content)) for row in rows)
    )
    turns = sum(1 for row in source if row.role == "user")
    # 窗口读满说明更早的消息已经进不了上下文，这时再按 token 判断就永远压不动了
    saturated = len(rows) >= db.HISTORY_LIMIT
    if (
        not saturated
        and projected < settings.context_hard_ceiling_tokens
        and turns < settings.summary_min_new_turns
    ):
        return summary, upto
    # 只按 token 触发：短对话攒满消息条数也不值得多花一次摘要调用
    if not saturated and projected < settings.context_high_watermark_tokens:
        return summary, upto
    source = source[: settings.summary_source_messages]
    text = await _summarize(summary, source)
    if not text:
        return summary, upto
    next_upto = int(source[-1].id)
    try:
        await conversations_db.save_summary_state(conv_id, text, next_upto)
    except Exception as exc:  # noqa: BLE001 - 摘要失败不影响本轮回答
        log.warning("会话摘要落库失败：%s", exc)
        return summary, upto
    return text, next_upto


async def _summarize(summary: str, rows: list) -> str:
    """调用小模型压缩旧消息；失败时用有界本地摘要兜底。"""
    lines = [
        f"{'用户' if row.role == 'user' else '助手'}：{str(row.content)[:600]}" for row in rows
    ]
    prompt = SUMMARY_PROMPT.format(
        max_chars=settings.summary_max_chars,
        summary=summary or "（无）",
        messages="\n".join(lines),
    )
    try:
        text = await providers.complete_text(
            prompt,
            settings.llm_classifier_model,
            max_tokens=min(settings.context_target_tokens, 1200),
        )
        text = text.strip()[: settings.summary_max_chars]
        if text:
            return text
    except Exception as exc:  # noqa: BLE001 - 摘要失败不能阻断回答
        log.warning("会话摘要模型不可用：%s", exc)
    return _local_summary(summary, rows)


def _local_summary(summary: str, rows: list) -> str:
    """模型不可用时的本地兜底：保留旧摘要和最近用户原话。"""
    items = [summary] if summary else []
    for row in rows:
        if row.role != "user":
            continue
        text = str(row.content).strip()[:160]
        if text:
            items.append(f"用户曾{text}")
    return "\n".join(items)[-settings.summary_max_chars :]

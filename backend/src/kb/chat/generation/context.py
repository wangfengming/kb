"""上下文预算与滚动摘要：自动压缩的触发判断、摘要生成与保存。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from kb import providers
from kb.chat.db import conversations as conversations_db
from kb.chat.db import messages as db
from kb.chat.utils import SUMMARY_PROMPT, estimate_tokens
from kb.common.config import settings

log = logging.getLogger(__name__)

# 摘要输入里单条消息的防爆上限：正常消息全量进摘要，只有用户粘长文、模型吐超长回答时
# 才切，避免一条消息吃掉整个输入预算。压缩取数和真实 prompt 用同一个值，预算才算得准
SUMMARY_LINE_CHARS = 8000
TRUNCATION_NOTE = "\n…（内容过长，已截断）"


def history_token_budget(summary: str) -> int:
    """历史预算只随摘要变化：证据多少不再移动历史窗口，前缀缓存才稳定。"""
    budget = settings.context_high_watermark_tokens - estimate_tokens(summary) - 500
    return max(800, budget)


def fit_text(text: str, budget: int) -> str:
    """按同一估算口径截断正文，截断说明也必须放得下。"""
    if budget <= 0:
        return ""
    if estimate_tokens(text) <= budget:
        return text
    if estimate_tokens(TRUNCATION_NOTE) >= budget:
        return ""
    low, high = 0, len(text)
    while low < high:
        end = (low + high + 1) // 2
        if estimate_tokens(text[:end] + TRUNCATION_NOTE) <= budget:
            low = end
        else:
            high = end - 1
    return text[:low] + TRUNCATION_NOTE


def compression_source(
    rows: list, tail_tokens: int, low_watermark: int, budget_tokens: int
) -> list:
    """从最早的消息开始吃，吃到上下文回落到低水位；单次输入不超过 token 预算。

    每次只压固定条数的话，水位线一碰就要再压一次，旧摘要会被反复整体重写，
    早期细节按重写次数衰减。一次压到低水位，才能把重写次数降到「每几十轮一次」。
    按 token 而不是字符算预算：同一段代码的字符数约是 token 数的 4 倍，中文约 1 倍，
    用字符做预算会让代码类会话的容量凭空缩水四分之三。
    吃不下（单次输入超预算）就停在预算处，剩下的等下次触发再压。
    """
    remaining = tail_tokens + sum(estimate_tokens(str(row.content)) for row in rows)
    picked: list = []
    used = 0
    for row in rows:
        if remaining <= low_watermark:
            break
        body = str(row.content)
        cost = estimate_tokens(body[:SUMMARY_LINE_CHARS])
        if picked and used + cost > budget_tokens:
            break
        picked.append(row)
        used += cost
        remaining -= estimate_tokens(body)
    return picked


@dataclass(frozen=True)
class Compaction:
    """一次压缩的取数计划：要压哪些消息、它们占多少上下文。

    取计划与执行分开，是为了让调用方在慢调用之前先把「压缩中」推给前端：
    一次从 128k 压到 16k 要几十秒，不给反馈界面看起来像卡死。
    """

    conv_id: str
    rows: list
    tokens: int


class CompactionError(Exception):
    """本轮未能生成或保存新摘要。"""


async def plan_compaction(
    conv_id: str, summary: str, upto: int, memory_text: str, *, before_id: int | None = None
) -> Compaction | None:
    """未摘要历史达到 token 高水位时选出要压缩的消息；None 表示本轮不用压。

    memory_text（记忆块渲染出来的那段）与摘要一样压缩不掉，但确实占上下文，所以计入触发判断——
    界面上的「距下次压缩」才和这里同口径。
    """
    rows = await db.load_retained_messages(conv_id, upto, before_id=before_id)
    keep_recent = settings.summary_raw_tail_turns * 2
    # 最近几轮保留原文：摘要只压更早的部分，但水位判断看完整上下文
    # 写成 len - keep_recent 而不是 rows[:-keep_recent]：后者在 keep_recent=0 时是 rows[:0]
    source = rows[: len(rows) - keep_recent] if len(rows) > keep_recent else []
    if not source:
        return None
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
        return None
    # 只按 token 触发：短对话攒满消息条数也不值得多花一次摘要调用
    if not saturated and projected < settings.context_high_watermark_tokens:
        return None
    tail_tokens = sum(estimate_tokens(str(row.content)) for row in rows[len(source) :])
    source = compression_source(
        source,
        tail_tokens,
        settings.context_low_watermark_tokens,
        settings.summary_input_tokens,
    )
    if not source:
        return None
    tokens = sum(estimate_tokens(str(row.content)) for row in source)
    return Compaction(conv_id, source, tokens)


async def run_compaction(plan: Compaction, summary: str) -> tuple[str, int]:
    """新摘要和消息边界保存成功后才返回；失败抛出 CompactionError。"""
    text = await _summarize(summary, plan.rows)
    next_upto = int(plan.rows[-1].id)
    try:
        await conversations_db.save_summary_state(plan.conv_id, text, next_upto)
    except Exception as exc:
        log.warning("会话摘要落库失败：%s", exc)
        raise CompactionError from exc
    return text, next_upto


def running_detail(plan: Compaction) -> str:
    """压缩开始时的轨迹文案。"""
    return f"把最早的 {len(plan.rows)} 条消息（约 {plan.tokens} tokens）压成摘要…"


def result_detail(plan: Compaction, compressed: str) -> str:
    """摘要保存成功后的轨迹文案。"""
    return f"压缩 {len(plan.rows)} 条消息（约 {plan.tokens} tokens）→ {len(compressed)} 字摘要"


async def _summarize(summary: str, rows: list) -> str:
    """仅接受模型生成的非空摘要，避免推进水位后丢掉未被总结的上下文。"""
    lines = [
        f"{'用户' if row.role == 'user' else '助手'}：{str(row.content)[:SUMMARY_LINE_CHARS]}"
        for row in rows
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
    except Exception as exc:
        log.warning("会话摘要模型不可用：%s", exc)
        raise CompactionError from exc
    text = text.strip()
    if not text:
        log.warning("会话摘要模型返回空摘要")
        raise CompactionError
    if len(text) > settings.summary_max_chars:
        log.warning("会话摘要超过长度上限：%d 字", len(text))
        raise CompactionError
    return text

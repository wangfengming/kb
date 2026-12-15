"""会话用量：上下文水位估算、累计 token 记账与快照。

水位口径与自动压缩共用「摘要 + 仍保留在上下文里的消息」，界面上的
「距下次压缩」才是真实触发条件，不会出现显示已满却迟迟不压的情况。
"""

from __future__ import annotations

import asyncio

from kb.chat.db import messages as db
from kb.chat.utils import estimate_tokens
from kb.common.config import settings
from kb.memory import service as memory_service
from kb.memory.utils import render_for_prompt

# 供应商字段；OpenAI 兼容实现不一定全给，缺的按 0 或由 prompt 推导
_USAGE_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "prompt_cache_hit_tokens",
    "prompt_cache_miss_tokens",
)


def merge_usage(*parts: dict | None) -> dict[str, int]:
    """合并一次回答里多段模型 usage（意图识别 + agent 各轮），返回累加值。

    缺 `prompt_cache_miss_tokens` 的实现用 `prompt_tokens - prompt_cache_hit_tokens`
    补，否则缓存命中率的分母会偏小。
    """
    total = dict.fromkeys(_USAGE_KEYS, 0)
    for part in parts:
        if not isinstance(part, dict):
            continue
        for key in _USAGE_KEYS:
            total[key] += _as_int(part.get(key))
        if not isinstance(part.get("prompt_cache_miss_tokens"), int):
            prompt = _as_int(part.get("prompt_tokens"))
            hit = _as_int(part.get("prompt_cache_hit_tokens"))
            total["prompt_cache_miss_tokens"] += max(0, prompt - hit)
    # total 统一按输入 + 输出重算，避免供应商把缓存或推理 token 重复计入
    total["total_tokens"] = total["prompt_tokens"] + total["completion_tokens"]
    return total


def context_payload(summary: str, memory_text: str, contents: list[str]) -> dict:
    """当前保留上下文的估算占用，以及自动压缩 / 硬上限两个阈值。

    记忆块渲染出的那段文本与摘要一样常驻上下文，压缩不掉，必须计入占用；
    `ratio` 不封顶：界面需要知道已经越过压缩水位，环形进度再自己截断。
    """
    used = (
        estimate_tokens(summary)
        + estimate_tokens(memory_text)
        + sum(estimate_tokens(text) for text in contents)
    )
    threshold = max(1, settings.context_high_watermark_tokens)
    return {
        "used_tokens": used,
        "compaction_at_tokens": threshold,
        "hard_ceiling_tokens": settings.context_hard_ceiling_tokens,
        "remaining_tokens": max(0, threshold - used),
        "ratio": round(used / threshold, 4),
    }


def cumulative_payload(row: dict | None) -> dict:
    """会话累计用量与缓存命中率；没有记录时返回全 0，前端无需区分空态。"""
    prompt = _as_int(row["input_tokens"]) if row else 0
    output = _as_int(row["output_tokens"]) if row else 0
    hit = _as_int(row["cache_hit_tokens"]) if row else 0
    miss = _as_int(row["cache_miss_tokens"]) if row else 0
    base = hit + miss or prompt
    return {
        "input_tokens": prompt,
        "output_tokens": output,
        "cache_hit_tokens": hit,
        "cache_miss_tokens": miss,
        "cache_hit_ratio": round(hit / base, 4) if base else 0.0,
    }


async def record(conv_id: str, usage: dict | None) -> None:
    """后台任务只记用量：标题、记忆抽取等不写消息的模型调用也要进会话累计。"""
    if not usage or not (usage.get("prompt_tokens") or usage.get("completion_tokens")):
        return
    await db.add_usage(conv_id, usage)


async def snapshot(conv_id: str) -> dict | None:
    """当前上下文水位与本会话累计用量；会话不存在返回 None。"""
    context_row, usage_row = await asyncio.gather(
        db.load_usage_context(conv_id),
        db.load_usage(conv_id),
    )
    if context_row is None:
        return None
    summary, memory_ids, contents = context_row
    memory_text = render_for_prompt(await memory_service.by_ids(memory_ids))
    return {
        "context": context_payload(summary, memory_text, contents),
        "cumulative": cumulative_payload(usage_row),
    }


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0

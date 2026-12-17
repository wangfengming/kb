"""搜历史会话工具：本会话已被压缩掉的原文，或其它会话。只做关键词，不做语义改写。"""

from __future__ import annotations

from typing import Literal

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from kb.chat.db import message_index
from kb.common.config import settings


class SearchHistoryArgs(BaseModel):
    """历史会话检索参数。"""

    query: str = Field(description="检索关键词：实体名、术语或原话片段，不要整句提问")
    scope: Literal["session", "all"] = Field(
        default="session",
        description="session：只搜本会话已被压缩掉的历史；all：搜其它会话",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=10,
        description="返回条数，默认 5；服务端另有上限，超出会按上限返回并说明命中总数",
    )


def build(conv_id: str, summary_upto: int) -> BaseTool:
    """按本轮的会话与摘要水位构造工具；命中不占引用编号、也不进检索流水。

    历史对话不是文档证据：混进引用面板会让「哪句来自资料」变模糊，
    它也不该影响「知识库资料是否充分」的判断。
    """

    async def search_history(
        query: str, scope: Literal["session", "all"] = "session", top_k: int = 5
    ) -> tuple[str, str]:
        if not query.strip():
            return "检索词为空：请给出实体名、术语或原话片段再试。", "参数不合法"
        limit = min(top_k, settings.history_search_top_k)
        if scope == "session":
            if not conv_id:
                return "本会话标识缺失，无法搜索会话内历史。", "缺少会话"
            if summary_upto <= 0:
                return (
                    "本会话还没有可检索的已压缩原文。",
                    "没有可搜的历史",
                )
            found = await message_index.search(
                query, conversation_id=conv_id, before_id=summary_upto, limit=limit
            )
            empty = (
                f"本会话被压缩掉的历史里没有与「{query}」相关的原文。"
                "换实体名或原话里的术语再试，或改用 scope=all 搜其它会话。"
            )
        else:
            found = await message_index.search(
                query, exclude_conversation_id=conv_id or None, limit=limit
            )
            empty = f"其它会话里没有与「{query}」相关的原文。换实体名或原话里的术语再试。"
        if not found.hits:
            return empty, "没有命中"
        return _render(found), _summary(found)

    # 本会话检索的范围由摘要边界决定；未建立边界的会话只能搜索其他会话。
    if summary_upto > 0:
        scope_hint = (
            "scope=session 搜本会话已被压缩掉的历史（上下文里已经看不到的部分），"
            "scope=all 搜其它会话。"
        )
    else:
        scope_hint = "本会话还没有被压缩过；只用 scope=all 搜其它会话。"

    return StructuredTool.from_function(
        coroutine=search_history,
        name="search_history",
        description=(
            "搜索历史对话原文。用户提到「之前/上次/我们说过/你上次讲的」时用它。"
            f"{scope_hint}"
            "它只按关键词命中原文，不能替代知识库检索。"
        ),
        args_schema=SearchHistoryArgs,
        response_format="content_and_artifact",
    )


def _summary(found: message_index.HistorySearch) -> str:
    """轨迹摘要；被上限截断时把真实命中数也写出来，界面上一眼看出没给全。"""
    if found.total > len(found.hits):
        return f"取前 {len(found.hits)} 条（共 {found.total} 条命中）"
    return f"命中 {len(found.hits)} 条历史"


def _footer(found: message_index.HistorySearch) -> str:
    """条数被上限截断时的说明；没截断就什么都不加。"""
    if found.total <= len(found.hits):
        return ""
    return (
        f"（只返回最相关的前 {len(found.hits)} 条；本次共命中 {found.total} 条消息，"
        "要更多就换更具体的说法再搜。）"
    )


def _caps(lengths: list[int], budget: int) -> list[int]:
    """把总预算分给各条：短的照原样，剩下的在长的之间均分。

    只砍最长的那一条会把全部损失压在单个命中上（而它往往正是最相关的那条），
    均分后每条都还读得下去，短消息（多数情况）完全不受影响。
    """
    caps = list(lengths)
    remaining = budget
    order = sorted(range(len(lengths)), key=lambda index: lengths[index])
    for pos, index in enumerate(order):
        share = remaining // (len(order) - pos)
        if lengths[index] <= share:
            caps[index] = lengths[index]
            remaining -= lengths[index]
            continue
        for rest in order[pos:]:
            caps[rest] = share
        break
    return caps


def _render(found: message_index.HistorySearch) -> str:
    """逐条排版：总长放得下就给全文，放不下才按比例截断，并写清每条原文多长。

    截断必须说清「本条共多少字、给到多少字」：否则模型会把工具的限制
    讲成「历史原文本身残缺」，把我们的预算问题说成用户的损失。
    """
    footer = _footer(found)
    suffix = f"\n\n{footer}" if footer else ""
    labels = [f"{message_index.label(hit)}：\n" for hit in found.hits]
    contents = [hit.content for hit in found.hits]
    lengths = [len(content) for content in contents]
    limit = max(0, settings.tool_max_chars)
    overhead = sum(map(len, labels)) + 2 * max(0, len(labels) - 1) + len(suffix)
    if sum(lengths) + overhead <= limit:
        return (
            "\n\n".join(label + content for label, content in zip(labels, contents, strict=True))
            + suffix
        )

    # 只有全文放不下时才预留裁剪说明，并按各条实际字数计算说明的最大长度。
    notes = sum(len(_truncated_note(length, length)) for length in lengths)
    budget = limit - overhead - notes
    if budget <= 0:
        return "历史检索结果超出工具预算，无法提供原文。"[:limit]
    blocks = [
        label + content[:cap] + (_truncated_note(len(content), cap) if cap < len(content) else "")
        for label, content, cap in zip(labels, contents, _caps(lengths, budget), strict=True)
    ]
    return "\n\n".join(blocks) + suffix


def _truncated_note(length: int, cap: int) -> str:
    return f"…（本条共 {length} 字，已给到前 {cap} 字）"

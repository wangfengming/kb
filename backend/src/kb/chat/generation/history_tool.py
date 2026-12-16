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
    top_k: int = Field(default=5, ge=1, le=10, description="返回条数，默认 5")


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
                    "本会话还没有被压缩掉的历史：所有内容都在当前上下文里，不必再搜。",
                    "没有可搜的历史",
                )
            hits = await message_index.search(
                query, conversation_id=conv_id, before_id=summary_upto, limit=limit
            )
            empty = (
                f"本会话被压缩掉的历史里没有与「{query}」相关的原文。"
                "换实体名或原话里的术语再试，或改用 scope=all 搜其它会话。"
            )
        else:
            hits = await message_index.search(
                query, exclude_conversation_id=conv_id or None, limit=limit
            )
            empty = f"其它会话里没有与「{query}」相关的原文。换实体名或原话里的术语再试。"
        if not hits:
            return empty, "没有命中"
        return _render(hits), f"命中 {len(hits)} 条历史"

    return StructuredTool.from_function(
        coroutine=search_history,
        name="search_history",
        description=(
            "搜索历史对话原文。用户提到「之前/上次/我们说过/你上次讲的」，"
            "或需要本会话已被压缩掉的细节时用它；"
            "scope=session 搜本会话（只返回上下文里已经看不到的部分），scope=all 搜其它会话。"
            "它只按关键词命中原文，不能替代知识库检索。"
        ),
        args_schema=SearchHistoryArgs,
        response_format="content_and_artifact",
    )


def _render(hits: list[message_index.HistoryHit]) -> str:
    """逐条排版并受工具预算约束；单条过长只说截断，不悄悄少给半句。"""
    lines: list[str] = []
    for hit in hits:
        body = hit.content[: settings.history_snippet_chars]
        cut = "…（片段已截断）" if len(hit.content) > len(body) else ""
        lines.append(f"{message_index.label(hit)}：\n{body}{cut}")
    return "\n\n".join(lines)[: settings.tool_max_chars]

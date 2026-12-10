"""LangChain 消息的通用读取：正文可能是字符串，也可能是内容块列表。"""

from __future__ import annotations

from langchain_core.messages import BaseMessage


def text_of(message: BaseMessage) -> str:
    """取消息正文；内容块模式下只取 text 块，忽略其它类型。"""
    content = message.content
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            parts.append(str(block.get("text") or ""))
    return "".join(parts)

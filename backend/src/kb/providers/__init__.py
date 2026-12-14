"""外部模型接入：embedding / rerank / 联网搜索 / 对话模型。

调用方统一 `from kb import providers` 取这里的公共能力；按协议拆分到子模块，
HTTP 重试、embedding 缓存这类实现细节留在各自模块里。
"""

from __future__ import annotations

from kb.common.errors import ProviderError
from kb.providers.embedding import EMBED_BATCH, embed, embed_query, reset_embed_cache
from kb.providers.http import close_client
from kb.providers.llm import chat_model, close_models, complete_text, stream_chat_with_tools
from kb.providers.rerank import rerank
from kb.providers.web import web_search

__all__ = [
    "EMBED_BATCH",
    "ProviderError",
    "chat_model",
    "close_client",
    "close_models",
    "complete_text",
    "embed",
    "embed_query",
    "rerank",
    "reset_embed_cache",
    "stream_chat_with_tools",
    "web_search",
]

"""Agent 可调用的工具：知识库检索、联网搜索、读网页。

工具用 LangChain 的 `StructuredTool` 定义：参数 schema 由 pydantic 模型生成，
调用时自动校验；返回值用 `content_and_artifact` 同时带上模型正文与轨迹摘要。
工具结果里的编号 [n] 是全局递增的引用编号，模型直接拿它标注，前端按同一套编号展示。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial

from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool, StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, Field, ValidationError

from kb import observability, providers
from kb.chat import urltool
from kb.common.cache import TTLCache
from kb.common.config import settings
from kb.common.utils.messages import text_of
from kb.retrieval.retrieval import Hit
from kb.retrieval.retrieval import search_knowledge as search_documents

log = logging.getLogger(__name__)

TOOL_LABELS = {
    "search_knowledge": "检索知识库",
    "web_search": "联网搜索",
    "read_url": "读取链接",
}

# 联网结果在进程内短时复用：重跑整轮、多轮读同一链接时，不必再等外部请求。
# 知识库检索不缓存：文档增删会让结果立刻过期，而且它本来就是本地查询。
_search_cache: TTLCache[list[dict]] = TTLCache(settings.web_cache_ttl_s, max_items=128)
_page_cache: TTLCache[tuple[str, str]] = TTLCache(settings.web_cache_ttl_s, max_items=64)

# 同 key 并发未命中只发一次外部请求；任务完成即移除，表的大小只跟在途请求数有关
_inflight: dict[str, asyncio.Task] = {}


def reset_cache() -> None:
    """清空工具结果缓存与在途合并表；测试与手动排查用。"""
    _search_cache.clear()
    _page_cache.clear()
    _inflight.clear()


async def _single_flight[T](
    key: str,
    cache: TTLCache[T],
    fetch: Callable[[], Awaitable[T]],
    *,
    label: str,
) -> T:
    """缓存未命中时合并同键并发请求。

    shield 让共享请求不受单个等待者取消影响：一个客户端断开，其他等待者照常拿到结果。
    """
    cached = cache.get(key)
    if cached is not None:
        log.info("%s命中缓存：%s", label, _log_key(key))
        return cached
    task = _inflight.get(key)
    if task is not None:
        log.info("%s合并同键并发请求：%s", label, _log_key(key))
        return await asyncio.shield(task)
    task = asyncio.ensure_future(_fetch_and_store(key, cache, fetch))
    _inflight[key] = task
    task.add_done_callback(lambda done: _finish_flight(key, done))
    return await asyncio.shield(task)


async def _fetch_and_store[T](key: str, cache: TTLCache[T], fetch: Callable[[], Awaitable[T]]) -> T:
    value = await fetch()
    cache.set(key, value)
    return value


def _finish_flight(key: str, task: asyncio.Task) -> None:
    # 只清理自己那条：reset_cache 之后同 key 可能已有新的在途任务
    if _inflight.get(key) is task:
        del _inflight[key]
    if not task.cancelled():
        # 所有等待者都已断开时没人取异常，这里读一次避免 "never retrieved" 告警
        task.exception()


def _log_key(key: str) -> str:
    """缓存键用 NUL 分隔搜索词与条数，日志里换成可读分隔符。"""
    return key.replace("\x00", " · ")


@dataclass
class Citations:
    """本轮所有引用，编号与工具结果里的 [n] 一一对应。"""

    items: list[dict] = field(default_factory=list)
    # 同一页被多次搜到很常见：同 URL / 同切片复用编号，避免引用面板被重复项灌满
    _keys: dict[tuple, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # 续写沿用上一条回答的引用：编号按 items 顺序保持，去重表按原顺序重建
        for index, item in enumerate(self.items, start=1):
            self._keys.setdefault(_source_key(item), index)

    def add(self, source: dict) -> int:
        key = _source_key(source)
        existing = self._keys.get(key)
        if existing is not None:
            return existing
        self.items.append(source)
        self._keys[key] = len(self.items)
        return len(self.items)

    def payload(self) -> list[dict]:
        """补上 1 起的编号：模型用 [n]，前端按同一套编号展示。"""
        return [{"index": index, **item} for index, item in enumerate(self.items, start=1)]


def _source_key(source: dict) -> tuple:
    if source.get("source_type") == "web":
        return ("web", source.get("url") or source.get("title"))
    return ("doc", source.get("doc_id"), (source.get("snippet") or "")[:120])


@dataclass
class ToolOutcome:
    """工具执行结果：给模型看的文本 + 给轨迹看的一句话摘要。"""

    text: str
    summary: str


class SearchKnowledgeArgs(BaseModel):
    """知识库检索参数。"""

    query: str = Field(description="检索用的问题或关键词")
    top_k: int = Field(default=6, ge=1, le=12, description="返回条数，默认 6")


class WebSearchArgs(BaseModel):
    """联网搜索参数。"""

    query: str = Field(description="搜索关键词")
    count: int = Field(default=5, ge=1, le=10, description="返回条数，默认 5")


class ReadUrlArgs(BaseModel):
    """网页读取参数。"""

    url: str = Field(description="要读取的网页地址")


def build(citations: Citations, doc_ids: list[str] | None) -> dict[str, BaseTool]:
    """按本轮请求构造工具：引用编号与文档过滤是请求级状态，不能做成全局单例。"""
    return {
        "search_knowledge": _knowledge_tool(citations, doc_ids),
        "web_search": _web_tool(citations),
        "read_url": _url_tool(citations),
    }


def _knowledge_tool(citations: Citations, doc_ids: list[str] | None) -> BaseTool:
    """知识库检索：命中切片带引用编号，未命中返回可读说明。"""

    async def search_knowledge(query: str, top_k: int = 6) -> tuple[str, str]:
        outcome = await search_documents(query, doc_ids, limit=max(1, min(top_k, 6)))
        if not outcome.hits:
            return "没有命中任何切片", outcome.summary
        return format_hits(outcome.hits, citations), outcome.summary

    return StructuredTool.from_function(
        coroutine=search_knowledge,
        name="search_knowledge",
        description="在用户上传的知识库文档里检索切片。事实性问题优先用它。",
        args_schema=SearchKnowledgeArgs,
        response_format="content_and_artifact",
    )


def _web_tool(citations: Citations) -> BaseTool:
    """联网搜索：结果按 URL 去重后统一编号。"""

    async def web_search(query: str, count: int = 5) -> tuple[str, str]:
        # 失败直接抛给上层，不进缓存；空结果也要缓存，短时内重查同样不会有结果
        results = await _single_flight(
            f"search:{query}\x00{count}",
            _search_cache,
            partial(providers.web_search, query, count),
            label="联网搜索",
        )
        if not results:
            return "搜索没有返回结果", "没有结果"
        lines: list[str] = []
        for item in results:
            index = citations.add({**item, "source_type": "web"})
            lines.append(f"[{index}] {item['title']}\n{item['snippet']}\n{item['url']}")
        return (
            "\n\n".join(lines)[: settings.tool_max_chars],
            f"返回 {len(results)} 条结果",
        )

    return StructuredTool.from_function(
        coroutine=web_search,
        name="web_search",
        description="在公网搜索最新信息。知识库没有答案或问题涉及外部实时信息时用它。",
        args_schema=WebSearchArgs,
        response_format="content_and_artifact",
    )


def _url_tool(citations: Citations) -> BaseTool:
    """读取单个网页正文；正文截断到工具预算内。"""

    async def read_url(url: str) -> tuple[str, str]:
        page = await _single_flight(
            f"page:{url}", _page_cache, partial(urltool.fetch_page, url), label="读取链接"
        )
        title, text = page
        index = citations.add(
            {"source_type": "web", "title": title, "url": url, "snippet": text[:300]}
        )
        body = text[: settings.tool_max_chars - 200]
        return f"[{index}] {title}\n{body}\n来源：{url}", f"{title}（{len(text)} 字）"

    return StructuredTool.from_function(
        coroutine=read_url,
        name="read_url",
        description="读取一个网页的正文。用户给出链接时用它。",
        args_schema=ReadUrlArgs,
        response_format="content_and_artifact",
    )


def specs(available: dict[str, BaseTool], names: list[str]) -> list[dict]:
    """转成模型可绑定的 OpenAI 工具定义，顺序按意图给的名单。"""
    return [convert_to_openai_tool(available[name]) for name in names if name in available]


async def run(tool: BaseTool | None, raw_args: str, call_id: str = "tool") -> ToolOutcome:
    """执行工具；参数解析失败或工具报错都转成文本，让模型自己决定下一步。"""
    if tool is None:
        return ToolOutcome("未知工具，请只调用已提供的工具", "未知工具")
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return ToolOutcome("参数不是合法 JSON，请重新调用并只传 JSON 对象", "参数解析失败")
    if not isinstance(args, dict):
        return ToolOutcome("参数必须是 JSON 对象", "参数解析失败")

    try:
        # 传 tool_call 结构才能拿到带 artifact 的 ToolMessage；缺了 id 时框架只返回正文
        message = await tool.ainvoke(
            {"type": "tool_call", "name": tool.name, "args": args, "id": call_id},
            config=observability.langchain_config(),
        )
    except ValidationError as exc:
        return ToolOutcome(_validation_text(exc), "参数不合法")
    except providers.ProviderError as exc:
        return ToolOutcome(f"工具执行失败：{exc}", f"失败：{exc}")
    except Exception as exc:  # noqa: BLE001 - 工具失败必须转成文本，让模型决定下一步
        log.warning("工具 %s 执行异常：%s", tool.name, exc)
        return ToolOutcome(f"工具执行失败：{exc}", "工具异常")

    text = text_of(message) if isinstance(message, BaseMessage) else str(message)
    artifact = getattr(message, "artifact", None)
    summary = artifact if isinstance(artifact, str) and artifact else "已执行"
    return ToolOutcome(text, summary)


def _validation_text(exc: ValidationError) -> str:
    """pydantic 的报错是英文：只取字段和第一条原因，保持能读懂的一句话。"""
    errors = exc.errors()
    first: dict = dict(errors[0]) if errors else {}
    location = ".".join(str(part) for part in first.get("loc", ()))
    reason = first.get("msg") or "参数校验失败"
    return f"参数不合法：{location} {reason}".strip()


def format_hits(hits: list[Hit], citations: Citations) -> str:
    """把命中切片格式化成带引用编号的证据块；预取与工具调用共用。"""
    lines: list[str] = []
    for hit in hits:
        index = citations.add(_hit_source(hit))
        lines.append(f"[{index}] {_hit_label(hit)}\n{hit.text[: settings.tool_hit_chars]}")
    return "\n\n".join(lines)[: settings.tool_max_chars]


def _hit_source(hit: Hit) -> dict:
    return {
        "source_type": "document",
        "doc_id": hit.doc_id,
        "doc_name": hit.doc_name,
        "page": hit.page,
        "heading_path": hit.heading_path,
        "snippet": hit.text[:300],
        "score": round(hit.score, 4),
    }


def _hit_label(hit: Hit) -> str:
    label = f"《{hit.doc_name}》"
    if hit.heading_path:
        label += f" > {hit.heading_path}"
    if hit.page:
        label += f"（第 {hit.page} 页）"
    return label

"""Agent 可调用的工具：知识库检索、联网搜索、读网页。

工具用 LangChain 的 `StructuredTool` 定义：参数 schema 由 pydantic 模型生成，
调用时自动校验；返回值用 `content_and_artifact` 同时带上模型正文与轨迹摘要。
工具结果里的编号 [n] 是全局递增的引用编号，模型直接拿它标注，前端按同一套编号展示。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from functools import partial

from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool, StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, Field, ValidationError

from kb import providers
from kb.chat.generation import sufficiency, urltool
from kb.common import observability
from kb.common.cache import TTLCache
from kb.common.config import settings
from kb.common.singleflight import SingleFlight
from kb.common.utils.messages import text_of
from kb.documents import db as documents_db
from kb.retrieval.retrieval import search_knowledge as search_documents
from kb.retrieval.types import Hit

log = logging.getLogger(__name__)

TOOL_LABELS = {
    "search_knowledge": "检索知识库",
    "read_document": "读取文档",
    "web_search": "联网搜索",
    "read_url": "读取链接",
}

# 联网结果在进程内短时复用：重跑整轮、多轮读同一链接时，不必再等外部请求。
# 知识库检索不缓存：文档增删会让结果立刻过期，而且它本来就是本地查询。
_search_cache: TTLCache[list[dict]] = TTLCache(settings.web_cache_ttl_s, max_items=128)
_page_cache: TTLCache[tuple[str, str]] = TTLCache(settings.web_cache_ttl_s, max_items=64)
_search_flight = SingleFlight(_search_cache)
_page_flight = SingleFlight(_page_cache)


def reset_cache() -> None:
    """清空工具结果缓存与在途合并表；测试与手动排查用。"""
    _search_flight.clear()
    _page_flight.clear()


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


class ReadDocumentArgs(BaseModel):
    """整篇读取参数。"""

    name: str = Field(
        min_length=1,
        description="文档名，可用 search_knowledge 结果里的《文件名》；只给能唯一定位的片段也行",
    )
    query: str = Field(
        default="",
        description="可选：要定位的段落关键词（实体名、时间、地点、收尾词或关键术语）。长篇文档用它读相关段落",
    )


class WebSearchArgs(BaseModel):
    """联网搜索参数。"""

    query: str = Field(description="搜索关键词")
    count: int = Field(default=5, ge=1, le=10, description="返回条数，默认 5")


class ReadUrlArgs(BaseModel):
    """网页读取参数。"""

    url: str = Field(description="要读取的网页地址")


def build(
    citations: Citations,
    doc_ids: list[str] | None,
    ledger: sufficiency.RetrievalLedger | None = None,
) -> dict[str, BaseTool]:
    """按本轮请求构造工具：引用编号、文档过滤与检索流水都是请求级状态。"""
    return {
        "search_knowledge": _knowledge_tool(citations, doc_ids, ledger),
        "read_document": _document_tool(citations, doc_ids, ledger),
        "web_search": _web_tool(citations),
        "read_url": _url_tool(citations),
    }


def _knowledge_tool(
    citations: Citations,
    doc_ids: list[str] | None,
    ledger: sufficiency.RetrievalLedger | None = None,
) -> BaseTool:
    """知识库检索：命中切片带引用编号，未命中返回可读说明，并记下结果事实。"""

    async def search_knowledge(query: str, top_k: int = 6) -> tuple[str, str]:
        outcome = await search_documents(
            query, doc_ids, limit=max(1, min(top_k, 6)), follow_up=True
        )
        if ledger is not None:
            ledger.add(sufficiency.RetrievalFact(query=query, hits=len(outcome.hits)))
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


def _document_tool(
    citations: Citations,
    doc_ids: list[str] | None,
    ledger: sufficiency.RetrievalLedger | None = None,
) -> BaseTool:
    """读单篇文档：小文档整篇返回，长篇按 query 定位相关段落，并记下结果事实。"""

    async def read_document(name: str, query: str = "") -> tuple[str, str]:
        row = await documents_db.find_markdown_by_name(name, doc_ids)
        if row is None:
            available = await documents_db.list_ready_names(doc_ids)
            hint = (
                "；可用文档：" + "、".join(f"《{item}》" for item in available) if available else ""
            )
            return f"没有找到文档「{name}」{hint}", "没有匹配文档"
        markdown = row.markdown or ""
        if query.strip():
            # 长篇不能只给开头：用同一套混合检索在单篇文档内定位相关段落。
            outcome = await search_documents(query, [str(row.id)], limit=6, follow_up=True)
            if ledger is not None:
                ledger.add(
                    sufficiency.RetrievalFact(
                        query=query, hits=len(outcome.hits), is_document_read=True
                    )
                )
            if not outcome.hits:
                return (
                    f"《{row.name}》里没有找到与「{query}」相关的段落；可以换实体名、关键术语或收尾词再试。",
                    "没有匹配段落",
                )
            return (
                f"《{row.name}》中与「{query}」最相关的段落：\n"
                f"{format_hits(outcome.hits, citations)}",
                outcome.summary,
            )
        body = markdown[: max(200, settings.tool_document_chars - 200)]
        # 截断必须告诉模型，否则它会拿前 5800 字断言“文档里没有”
        note = (
            f"，以下为前 {len(body)} 字；文档较长，建议带 query 读取相关段落，不要据此断言全文"
            if len(body) < len(markdown)
            else ""
        )
        index = citations.add(
            {
                "source_type": "document",
                "doc_id": str(row.id),
                "doc_name": row.name,
                "page": None,
                "heading_path": "",
                "snippet": markdown[:300],
                "score": 1.0,
            }
        )
        if ledger is not None:
            # 不带 query 的整篇读取算一次动作，但没有「命中几条」这个概念
            ledger.add(sufficiency.RetrievalFact(query="", hits=1, is_document_read=True))
        return (
            f"[{index}] 《{row.name}》（共 {len(markdown)} 字{note}）\n{body}",
            f"《{row.name}》（{len(markdown)} 字）",
        )

    return StructuredTool.from_function(
        coroutine=read_document,
        name="read_document",
        description=(
            "按文档名读取已解析文档。需要通读、汇总、统计起止时间或跨多个切片找信息时用它；"
            "长篇文档带 query（实体名、时间、地点、收尾词或关键术语）读取相关段落，不要只看开头；"
            "先用 search_knowledge 确认文档名。"
        ),
        args_schema=ReadDocumentArgs,
        response_format="content_and_artifact",
    )


def _web_tool(citations: Citations) -> BaseTool:
    """联网搜索：结果按 URL 去重后统一编号。"""

    async def web_search(query: str, count: int = 5) -> tuple[str, str]:
        # 失败直接抛给上层，不进缓存；空结果也要缓存，短时内重查同样不会有结果
        results = await _search_flight.run(
            f"search:{query}\x00{count}",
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
        page = await _page_flight.run(
            f"page:{url}", partial(urltool.fetch_page, url), label="读取链接"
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
    """把命中切片格式化成带引用编号的证据块；预取与工具调用共用。

    按条累加而不是最后整体截断：整体截断会把最后一段切在半句上，
    模型看不到后半段，容易把“没读到”当成“原文到这里就结束”。
    """
    blocks: list[str] = []
    used = 0
    skipped = 0
    for hit in hits:
        label = _hit_label(hit)
        body = hit.text[: settings.tool_hit_chars]
        # 编号最多三位再加上方括号与换行，先按固定开销估算
        cost = len(label) + len(body) + 10
        if blocks and used + cost > settings.tool_max_chars:
            skipped += 1
            continue
        index = citations.add(_hit_source(hit))
        blocks.append(f"[{index}] {label}\n{body}")
        used += cost
    text = "\n\n".join(blocks)
    if skipped:
        text += f"\n\n（另有 {skipped} 条命中因长度未展示，需要更多证据时请缩小检索词后重查）"
    return text


def _hit_source(hit: Hit) -> dict:
    source: dict[str, object] = {
        "source_type": "document",
        "doc_id": hit.doc_id,
        "doc_name": hit.doc_name,
        "page": hit.page,
        "heading_path": hit.heading_path,
        "snippet": hit.text[:300],
    }
    # 后文补读的切片没有 rerank 分：不带这个字段，前端才不会显示“相关度 0”
    if hit.score > 0:
        source["score"] = round(hit.score, 4)
    return source


def _hit_label(hit: Hit) -> str:
    label = f"《{hit.doc_name}》"
    if hit.heading_path:
        label += f" > {hit.heading_path}"
    if hit.page:
        label += f"（第 {hit.page} 页）"
    return label

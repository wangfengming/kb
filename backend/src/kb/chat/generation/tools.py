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
from sqlalchemy.engine import Row

from kb import providers
from kb.chat.generation import sufficiency, urltool
from kb.chat.generation.evidence import Citations, format_hits, quality_note
from kb.common import observability
from kb.common.cache import TTLCache
from kb.common.config import settings
from kb.common.singleflight import SingleFlight
from kb.common.utils.messages import text_of
from kb.documents import db as documents_db
from kb.retrieval.retrieval import search_knowledge as search_documents
from kb.retrieval.types import SearchOutcome

log = logging.getLogger(__name__)

TOOL_LABELS = {
    "search_knowledge": "检索知识库",
    "read_document": "读取文档",
    "web_search": "联网搜索",
    "read_url": "读取链接",
}

FOLLOW_UP_HINT = (
    "（检索层已按命中位置补读后文；如果上面已经包含当前问题的最终结果，直接作答，"
    "不要再为同一问题检索或读文档。）"
)

# 联网结果在进程内短时复用：重跑整轮、多轮读同一链接时，不必再等外部请求。
# 知识库检索不做进程级缓存：文档增删会让结果立刻过期；只在同一轮内复用，
# 见 RetrievalMemo。
_search_cache: TTLCache[list[dict]] = TTLCache(settings.web_cache_ttl_s, max_items=128)
_page_cache: TTLCache[tuple[str, str]] = TTLCache(settings.web_cache_ttl_s, max_items=64)
_search_flight = SingleFlight(_search_cache)
_page_flight = SingleFlight(_page_cache)


def reset_cache() -> None:
    """清空工具结果缓存与在途合并表；测试与手动排查用。"""
    _search_flight.clear()
    _page_flight.clear()


@dataclass
class ToolOutcome:
    """工具执行结果：给模型看的文本 + 给轨迹看的一句话摘要。"""

    text: str
    summary: str


@dataclass(frozen=True)
class MemoEntry:
    """一次检索的可复用结果；shown_ids 用于重复调用时恢复去重标记。"""

    text: str
    hits: int
    shown_ids: tuple[int, ...] = ()


@dataclass
class RetrievalMemo:
    """同一轮内的检索复用与去重表。

    一轮里文档集合不变（上传、删除是分钟级动作），同一查询重跑只是白花一次
    embedding + ES + pgvector + rerank；不同查询命中同一段时，正文也只发一次。
    跨轮不缓存，文档增删立即生效。
    """

    # 键由工具名、文档范围与归一化查询组成；值含正文、命中条数与本次展示过的切片
    results: dict[tuple[str, ...], MemoEntry] = field(default_factory=dict)
    # 已发给模型的切片 id：不同查询命中同一段时只保留第一次的正文
    shown_hits: set[int] = field(default_factory=set)

    def reuse(self, key: tuple[str, ...]) -> MemoEntry | None:
        return self.results.get(key)

    def remember(
        self, key: tuple[str, ...], text: str, hits: int, shown_ids: set[int] | None = None
    ) -> None:
        self.results.setdefault(key, MemoEntry(text, hits, tuple(shown_ids or ())))


def _reused(cached: MemoEntry) -> tuple[str, str]:
    """重复调用直接返回上次结果：模型要的是证据，不是再等一次检索。"""
    note = "这次调用与之前完全相同，结果没有变化，已省略重复检索；换检索词或换文档才能拿到新证据"
    return f"{cached.text}\n\n（{note}）", f"重复调用，复用上次 {cached.hits} 段"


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
    memo: RetrievalMemo | None = None,
) -> dict[str, BaseTool]:
    """按本轮请求构造工具：引用编号、文档过滤与检索流水都是请求级状态。"""
    scope = _ToolScope(citations, doc_ids, ledger, memo)
    return {
        "search_knowledge": _knowledge_tool(scope),
        "read_document": _document_tool(scope),
        "web_search": _web_tool(citations),
        "read_url": _url_tool(citations),
    }


@dataclass(frozen=True)
class _ToolScope:
    """一次请求内检索类工具共享的请求级状态：引用编号、文档过滤、检索流水与复用表。"""

    citations: Citations
    doc_ids: list[str] | None
    ledger: sufficiency.RetrievalLedger | None = None
    memo: RetrievalMemo | None = None


def _knowledge_tool(scope: _ToolScope) -> BaseTool:
    """知识库检索：命中切片带引用编号，未命中返回可读说明，并记下结果事实。"""

    async def search_knowledge(query: str, top_k: int = 6) -> tuple[str, str]:
        return await _search_knowledge(scope, query, max(1, min(top_k, 6)))

    return StructuredTool.from_function(
        coroutine=search_knowledge,
        name="search_knowledge",
        description="在用户上传的知识库文档里检索切片。事实性问题优先用它。",
        args_schema=SearchKnowledgeArgs,
        response_format="content_and_artifact",
    )


async def _search_knowledge(scope: _ToolScope, query: str, limit: int) -> tuple[str, str]:
    """同一查询在一轮内复用上次结果；首次查询才真的跑检索并记录事实。"""
    key = ("knowledge", sufficiency.normalize(query), str(limit))
    cached = scope.memo.reuse(key) if scope.memo is not None else None
    if cached is not None:
        if scope.memo is not None:
            scope.memo.shown_hits.update(cached.shown_ids)
        return _reused(cached)
    outcome = await search_documents(query, scope.doc_ids, limit=limit, follow_up=True)
    if scope.ledger is not None:
        scope.ledger.add(sufficiency.RetrievalFact(query=query, hits=len(outcome.hits)))
    before = set(scope.memo.shown_hits) if scope.memo is not None else set()
    text, added = _search_text(scope, outcome)
    if scope.memo is not None:
        scope.memo.remember(key, text, len(outcome.hits), scope.memo.shown_hits - before)
    return text, _summary(outcome, added)


def _search_text(scope: _ToolScope, outcome: SearchOutcome) -> tuple[str, int]:
    """检索结果正文：跳过已展示切片；全为旧证据时直接告诉模型不用再查。"""
    if not outcome.hits:
        return "没有命中任何切片", 0
    note = "这次命中的切片都在前面展示过，不重复发送；直接使用已有证据作答。"
    return _evidence_text(scope, outcome, repeat_note=note)


def _evidence_text(
    scope: _ToolScope,
    outcome: SearchOutcome,
    *,
    lead: str = "",
    repeat_note: str,
) -> tuple[str, int]:
    """按请求级去重表渲染证据；返回正文与本次新增的切片数。"""
    shown = scope.memo.shown_hits if scope.memo is not None else None
    before = len(shown) if shown is not None else 0
    text = format_hits(
        outcome.hits,
        scope.citations,
        quality=quality_note(outcome),
        seen_ids=shown,
    )
    added = len(shown) - before if shown is not None else len(outcome.hits)
    if added == 0:
        text = repeat_note
    elif lead:
        text = f"{lead}{text}"
    if outcome.follow_up:
        text = f"{text}\n\n{FOLLOW_UP_HINT}"
    return text, added


def _summary(outcome: SearchOutcome, added: int) -> str:
    """轨迹摘要：本次只新增一部分时把新增数说清，避免看起来像又拿了全量证据。"""
    if added == len(outcome.hits):
        return outcome.summary
    return f"{outcome.summary}；本次新增 {added} 段"


def _document_tool(scope: _ToolScope) -> BaseTool:
    """读单篇文档：小文档整篇返回，长篇按 query 定位相关段落，并记下结果事实。"""

    async def read_document(name: str, query: str = "") -> tuple[str, str]:
        row = await documents_db.find_markdown_by_name(name, scope.doc_ids)
        if row is None:
            return await _missing_document(name, scope.doc_ids)
        if query.strip():
            return await _search_in_document(scope, row, query)
        return _whole_document(scope, row, row.markdown or "")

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


async def _missing_document(name: str, doc_ids: list[str] | None) -> tuple[str, str]:
    """没找到文档时把可用文档名带回去，免得模型继续猜。"""
    available = await documents_db.list_ready_names(doc_ids)
    hint = "；可用文档：" + "、".join(f"《{item}》" for item in available) if available else ""
    return f"没有找到文档「{name}」{hint}", "没有匹配文档"


async def _search_in_document(scope: _ToolScope, row: Row, query: str) -> tuple[str, str]:
    """长篇不能只给开头：用同一套混合检索在单篇文档内定位相关段落。"""
    key = ("document", str(row.id), sufficiency.normalize(query))
    cached = scope.memo.reuse(key) if scope.memo is not None else None
    if cached is not None:
        if scope.memo is not None:
            scope.memo.shown_hits.update(cached.shown_ids)
        return _reused(cached)
    outcome = await search_documents(query, [str(row.id)], limit=6, follow_up=True)
    if scope.ledger is not None:
        scope.ledger.add(
            sufficiency.RetrievalFact(query=query, hits=len(outcome.hits), is_document_read=True)
        )
    before = set(scope.memo.shown_hits) if scope.memo is not None else set()
    if outcome.hits:
        note = (
            f"《{row.name}》中与「{query}」相关的段落都已展示过，不重复发送；直接使用已有证据作答。"
        )
        text, added = _evidence_text(
            scope,
            outcome,
            lead=f"《{row.name}》中与「{query}」最相关的段落：\n",
            repeat_note=note,
        )
    else:
        added = 0
        text = (
            f"《{row.name}》里没有找到与「{query}」相关的段落；可以换实体名、关键术语或收尾词再试。"
        )
    if scope.memo is not None:
        scope.memo.remember(key, text, len(outcome.hits), scope.memo.shown_hits - before)
    return text, _summary(outcome, added) if outcome.hits else "没有匹配段落"


def _whole_document(scope: _ToolScope, row: Row, markdown: str) -> tuple[str, str]:
    """整篇返回一小段正文；截断必须说清，否则模型会拿开头断言全文。"""
    body = markdown[: max(200, settings.tool_document_chars - 200)]
    note = (
        f"，以下为前 {len(body)} 字；文档较长，建议带 query 读取相关段落，不要据此断言全文"
        if len(body) < len(markdown)
        else ""
    )
    index = scope.citations.add(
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
    if scope.ledger is not None:
        # 不带 query 的整篇读取算一次动作，但没有「命中几条」这个概念
        scope.ledger.add(sufficiency.RetrievalFact(query="", hits=1, is_document_read=True))
    return (
        f"[{index}] 《{row.name}》（共 {len(markdown)} 字{note}）\n{body}",
        f"《{row.name}》（{len(markdown)} 字）",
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

"""Agent 可调用的工具：知识库检索、联网搜索、读网页。

工具结果里的编号 [n] 是全局递增的引用编号，模型直接拿它标注，前端按同一套编号展示。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from kb.common.config import settings
from kb.common.service import providers, urltool
from kb.common.service.retrieval import Hit, search_knowledge

SPECS: dict[str, dict] = {
    "search_knowledge": {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "在用户上传的知识库文档里检索切片。事实性问题优先用它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索用的问题或关键词"},
                    "top_k": {
                        "type": "integer",
                        "description": "返回条数，默认 6",
                        "minimum": 1,
                        "maximum": 12,
                    },
                },
                "required": ["query"],
            },
        },
    },
    "web_search": {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "在公网搜索最新信息。知识库没有答案或问题涉及外部实时信息时用它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "count": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
            },
        },
    },
    "read_url": {
        "type": "function",
        "function": {
            "name": "read_url",
            "description": "读取一个网页的正文。用户给出链接时用它。",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
}

TOOL_LABELS = {
    "search_knowledge": "检索知识库",
    "web_search": "联网搜索",
    "read_url": "读取链接",
}


@dataclass
class Citations:
    """本轮所有引用，编号与工具结果里的 [n] 一一对应。"""

    items: list[dict] = field(default_factory=list)
    # 同一页被多次搜到很常见：同 URL / 同切片复用编号，避免引用面板被重复项灌满
    _keys: dict[tuple, int] = field(default_factory=dict)

    def add(self, source: dict) -> int:
        key = _source_key(source)
        existing = self._keys.get(key)
        if existing is not None:
            return existing
        self.items.append(source)
        self._keys[key] = len(self.items)
        return len(self.items)


def _source_key(source: dict) -> tuple:
    if source.get("source_type") == "web":
        return ("web", source.get("url") or source.get("title"))
    return ("doc", source.get("doc_id"), (source.get("snippet") or "")[:120])


@dataclass
class ToolOutcome:
    """工具执行结果：给模型看的文本 + 给轨迹看的一句话摘要。"""

    text: str
    summary: str


def specs_for(names: list[str]) -> list[dict]:
    return [SPECS[name] for name in names if name in SPECS]


async def run(
    name: str, raw_args: str, citations: Citations, doc_ids: list[str] | None
) -> ToolOutcome:
    """执行工具；参数解析失败或工具报错都转成文本，让模型自己决定下一步。"""
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return ToolOutcome("参数不是合法 JSON，请重新调用并只传 JSON 对象", "参数解析失败")

    try:
        if name == "search_knowledge":
            return await _search_knowledge(args, citations, doc_ids)
        if name == "web_search":
            return await _web_search(args, citations)
        if name == "read_url":
            return await _read_url(args, citations)
    except providers.ProviderError as exc:
        return ToolOutcome(f"工具执行失败：{exc}", f"失败：{exc}")
    except urltool.FetchError as exc:
        return ToolOutcome(f"读取失败：{exc}", f"失败：{exc}")
    return ToolOutcome(f"未知工具：{name}", "未知工具")


async def _search_knowledge(
    args: dict, citations: Citations, doc_ids: list[str] | None
) -> ToolOutcome:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolOutcome("query 不能为空", "query 为空")
    top_k = int(args.get("top_k") or settings.retrieval_context_k)
    outcome = await search_knowledge(query, doc_ids, limit=max(1, min(top_k, 6)))
    hits = outcome.hits
    if not hits:
        return ToolOutcome("没有命中任何切片", outcome.summary)

    text = format_hits(hits, citations)
    return ToolOutcome(text, outcome.summary)


async def _web_search(args: dict, citations: Citations) -> ToolOutcome:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolOutcome("query 不能为空", "query 为空")
    count = max(1, min(int(args.get("count") or 5), 10))
    results = await providers.web_search(query, count)
    if not results:
        return ToolOutcome("搜索没有返回结果", "没有结果")

    lines: list[str] = []
    for item in results:
        index = citations.add({**item, "source_type": "web"})
        lines.append(f"[{index}] {item['title']}\n{item['snippet']}\n{item['url']}")
    return ToolOutcome("\n\n".join(lines)[: settings.tool_max_chars], f"返回 {len(results)} 条结果")


async def _read_url(args: dict, citations: Citations) -> ToolOutcome:
    url = str(args.get("url") or "").strip()
    if not url:
        return ToolOutcome("url 不能为空", "url 为空")
    title, text = await urltool.fetch_page(url)
    index = citations.add({"source_type": "web", "title": title, "url": url, "snippet": text[:300]})
    body = text[: settings.tool_max_chars - 200]
    return ToolOutcome(f"[{index}] {title}\n{body}\n来源：{url}", f"{title}（{len(text)} 字）")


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

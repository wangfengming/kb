"""证据排版：引用编号、相关度说明与证据块。

模型看到的所有证据都由这里产出：编号与前端引用面板一一对应，工具只负责取数，
评测与联网/知识库两条路径复用同一套格式。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kb.common.config import settings
from kb.retrieval.types import Hit, SearchOutcome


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

    def rewind(self, count: int) -> None:
        """丢弃未展示的尾部引用，保留前面已发给模型的编号。"""
        for source in self.items[count:]:
            del self._keys[_source_key(source)]
        del self.items[count:]


def format_web_hits(results: list[dict], citations: Citations) -> tuple[str, int]:
    """只给完整放入工具正文的网页结果分配引用。"""
    lines: list[str] = []
    used = 0
    for item in results:
        before = len(citations.items)
        index = citations.add({**item, "source_type": "web"})
        line = f"[{index}] {item['title']}\n{item['snippet']}\n{item['url']}"
        cost = len(line) + (2 if lines else 0)
        if used + cost > settings.tool_max_chars:
            citations.rewind(before)
            break
        lines.append(line)
        used += cost
    return "\n\n".join(lines), len(lines)


def _source_key(source: dict) -> tuple:
    if source.get("source_type") == "web":
        return ("web", source.get("url") or source.get("title"))
    return ("doc", source.get("doc_id"), (source.get("snippet") or "")[:120])


def format_hits(
    hits: list[Hit],
    citations: Citations,
    *,
    quality: str = "",
    seen_ids: set[int] | None = None,
) -> str:
    """把命中切片格式化成带引用编号的证据块；问答与评测共用。

    按条累加而不是最后整体截断：整体截断会把最后一段切在半句上，
    模型看不到后半段，容易把“没读到”当成“原文到这里就结束”。
    quality 是检索层给出的相关度说明，放在证据块之前，让模型知道这批证据有多可信。
    传入 seen_ids 时跳过已展示切片，并把本次实际展示的切片写回；超预算未展示的不写回，
    留给后续工具再试。
    """
    blocks, notes = _collect_blocks(hits, citations, seen_ids)
    text = "\n\n".join([*blocks, *notes])
    if quality:
        return f"{quality}\n\n{text}" if text else quality
    return text


def _collect_blocks(
    hits: list[Hit], citations: Citations, seen_ids: set[int] | None
) -> tuple[list[str], list[str]]:
    """逐条渲染证据块并返回块与说明；seen_ids 只提交实际展示的切片。"""
    blocks: list[str] = []
    notes: list[str] = []
    used = skipped = duplicates = 0
    shown = set(seen_ids) if seen_ids is not None else None
    for hit in hits:
        if shown is not None and hit.id in shown:
            duplicates += 1
            continue
        label = _hit_label(hit)
        body = hit.text[: settings.tool_hit_chars]
        # 编号最多三位再加上方括号与换行，先按固定开销估算
        cost = len(label) + len(body) + 10
        if blocks and used + cost > settings.tool_max_chars:
            skipped += 1
            continue
        index = citations.add(_hit_source(hit))
        blocks.append(f"[{index}] {label}\n{body}")
        if shown is not None:
            shown.add(hit.id)
        used += cost
    if seen_ids is not None and shown is not None:
        # 循环结束后再提交：中途异常不会留下“已展示”但正文没发出去的切片
        seen_ids.update(shown)
    if skipped:
        notes.append(f"（另有 {skipped} 条命中因长度未展示，需要更多证据时请缩小检索词后重查）")
    if duplicates:
        notes.append(f"（另有 {duplicates} 段与前文重复，已省略）")
    return blocks, notes


def quality_note(outcome: SearchOutcome) -> str:
    """把检索置信度写成一句给模型看的话，替代额外一次 LLM 判定。

    只有重排分能当置信度用；降级到本地融合时分数是 RRF 量纲（约 0.01），
    不能拿它说“相关度很低”，要明确告诉模型这批证据没有重排过。
    """
    scores = [hit.score for hit in outcome.hits if hit.score > 0]
    if not scores:
        return ""
    top = max(scores)
    if not outcome.reranked or top < settings.rerank_score_floor:
        return "相关度：本次未重排或重排不可用，按关键词与向量融合排序，可能包含弱相关切片。"
    if top >= settings.rerank_weak_score:
        return f"相关度：最高 {top:.2f}/1.00。"
    # 只描述事实，不写“去换词重查”：最后一步没有工具，这类指令会让模型把
    # 工具调用标记当正文吐出来
    return (
        f"相关度：最高 {top:.2f}/1.00，仅略高于门槛 {settings.rerank_score_floor:.2f}，证据偏弱。"
    )


def empty_search_text(outcome: SearchOutcome) -> str:
    """依赖故障时，告诉模型本次检索未查完整。"""
    if outcome.status in {"degraded", "unavailable"}:
        return f"本次检索未完整执行：{outcome.summary}。暂无法确认库内是否有相关资料。"
    if outcome.status == "weak":
        return "本次找到了候选片段，但相关性不足，无法用作回答依据。"
    return "没有命中任何切片"


def _hit_source(hit: Hit) -> dict:
    source: dict[str, object] = {
        "source_type": "document",
        "doc_id": hit.doc_id,
        "doc_name": hit.doc_name,
        "page": hit.page,
        "heading_path": hit.heading_path,
        # 引用面板要能展开看完整切片：给全文，模型侧仍由 format_hits 按 tool_hit_chars 截断
        "snippet": hit.text,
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

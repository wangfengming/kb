"""结构感知分块：按标题层级聚合，表格按行切并重复表头。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from kb.common.utils.parsing import Block

# 切得太短会把一段工作经历拆成多块，日期和岗位名分散后既召不回也读不全；
# 这个长度仍远小于 embedding 的输入上限，按句切分后再带 10% 重叠。
MAX_CHARS = 800
OVERLAP = 80
PARENT_LIMIT = 3000

_SENTENCE_END = re.compile(r"[。！？；!?;\n]")


@dataclass
class Chunk:
    ord: int
    text: str
    heading_path: str
    page: int | None
    parent_text: str | None
    ocr: bool


@dataclass
class _Section:
    heading_path: str
    blocks: list[Block]


def build_chunks(blocks: list[Block], doc_name: str) -> list[Chunk]:
    sections = _group_by_heading(blocks)
    chunks: list[Chunk] = []
    for section in sections:
        if not section.blocks:
            continue
        prefix = _prefix(doc_name, section.heading_path)
        prose = [b for b in section.blocks if b.kind != "table"]
        tables = [b for b in section.blocks if b.kind == "table"]

        if prose:
            text = "\n".join(b.text for b in prose)
            pages = [b.page for b in prose if b.page]
            ocr = any(b.ocr for b in prose)
            parent = (prefix + "\n" + text)[:PARENT_LIMIT]
            for piece in _split_text(text):
                chunks.append(
                    Chunk(
                        ord=len(chunks),
                        text=f"{prefix}\n{piece}",
                        heading_path=section.heading_path,
                        page=pages[0] if pages else None,
                        parent_text=parent,
                        ocr=ocr,
                    )
                )

        for table in tables:
            header, rows = _split_table(table.text)
            for piece in _split_rows(header, rows):
                chunks.append(
                    Chunk(
                        ord=len(chunks),
                        text=f"{prefix}\n{piece}",
                        heading_path=section.heading_path,
                        page=table.page,
                        parent_text=None,  # 表格块自身完整，不需要父块
                        ocr=table.ocr,
                    )
                )
    return chunks


def _group_by_heading(blocks: list[Block]) -> list[_Section]:
    stack: list[tuple[int, str]] = []
    current = _Section(heading_path="", blocks=[])
    # 首个标题之前的内容也要保留，否则无标题文档会整篇丢失
    sections: list[_Section] = [current]

    for block in blocks:
        if block.kind == "heading":
            level = max(block.level, 1)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, block.text.strip()))
            current = _Section(heading_path=" > ".join(text for _, text in stack), blocks=[])
            sections.append(current)
            continue

        current.blocks.append(block)

    return [s for s in sections if s.blocks]


def _prefix(doc_name: str, heading_path: str) -> str:
    doc = f"《{doc_name}》"
    return f"{doc} > {heading_path}" if heading_path else doc


def _split_text(text: str) -> list[str]:
    """按句子边界切，保证不超过 MAX_CHARS，带 10% 重叠。"""
    text = text.strip()
    if len(text) <= MAX_CHARS:
        return [text] if text else []

    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + MAX_CHARS, len(text))
        if end < len(text):
            window = text[start:end]
            cut = max((m.start() for m in _SENTENCE_END.finditer(window)), default=-1)
            if cut > MAX_CHARS // 3:
                end = start + cut + 1
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - OVERLAP, start + 1)
    return [p for p in pieces if p]


def _split_table(text: str) -> tuple[str, list[str]]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return "", []
    # markdown 表格：前两行是表头 + 分隔线
    if len(lines) >= 2 and set(lines[1].replace("|", "").strip()) <= {"-", ":", " "}:
        return "\n".join(lines[:2]), lines[2:]
    return lines[0], lines[1:]


def _split_rows(header: str, rows: list[str], limit: int = 900) -> list[str]:
    if not rows:
        return [header] if header else []

    pieces: list[str] = []
    buf: list[str] = []
    size = len(header or "")
    for row in rows:
        if buf and size + len(row) > limit:
            pieces.append("\n".join(([header] if header else []) + buf))
            buf, size = [], len(header or "")
        buf.append(row)
        size += len(row) + 1
    if buf:
        pieces.append("\n".join(([header] if header else []) + buf))
    return pieces

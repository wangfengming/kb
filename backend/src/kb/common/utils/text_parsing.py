"""纯文本格式解析：TXT / Markdown / CSV / HTML → IR。

parsing.py 已经承载 PDF / Office / docling 三条重路径；文本格式只是编码与
轻量结构转换，单独成文件后两边都在 400 行以内。
"""

from __future__ import annotations

import codecs
import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path

from kb.common.config import settings
from kb.common.utils.ir import Block, ParsedDoc, ParseError

TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".csv", ".html", ".htm"}


def parse_text_document(path: Path, suffix: str) -> ParsedDoc:
    """按扩展名分发文本格式；只处理 TEXT_SUFFIXES。"""
    if suffix in {".md", ".markdown"}:
        return _parse_markdown(path)
    if suffix == ".txt":
        return _parse_text(path)
    if suffix == ".csv":
        return _parse_csv(path)
    if suffix in {".html", ".htm"}:
        return _parse_html(path)
    raise ParseError(f"不支持的文本类型：{suffix}")


# ---------------------------------------------------------------- 纯文本 / Markdown

_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
_MD_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+)$")
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_COMMENT = re.compile(r"<!--.*?-->", re.S)
_MD_FENCE = re.compile(r"^\s*(```|~~~)")


def _read_text(path: Path) -> str:
    """按常见编码读文本；中文文件经常是 GB18030，不能只试 UTF-8。"""
    if path.stat().st_size > settings.max_text_bytes:
        limit = settings.max_text_bytes
        readable = f"{limit // 1024 // 1024} MB" if limit >= 1024 * 1024 else f"{limit} 字节"
        raise ParseError(f"文本文件超过 {readable}")
    raw = path.read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in _TEXT_ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _check_text_size(text: str) -> None:
    if len(text) > settings.max_text_chars:
        raise ParseError(f"文本超过 {settings.max_text_chars} 字符")


def _clean_inline(text: str) -> str:
    """去掉图片/链接的 URL 与注释，只留人读的文字。"""
    text = _MD_COMMENT.sub("", text)
    text = _MD_IMAGE.sub(lambda match: match.group(1).strip(), text)
    text = _MD_LINK.sub(lambda match: match.group(1).strip(), text)
    return text.strip()


def _parse_text(path: Path) -> ParsedDoc:
    text = _read_text(path)
    _check_text_size(text)
    blocks = [
        Block(kind="text", text=part.strip()) for part in re.split(r"\n\s*\n", text) if part.strip()
    ]
    if not blocks:
        raise ParseError("没有解析出任何文本")
    return ParsedDoc(blocks=blocks)


def _strip_html_comments(text: str) -> str:
    """去掉 Markdown 里的 HTML 注释，围栏代码块内的注释保留。

    Kubernetes 等上游中文文档会把英文原文包在 <!-- --> 里；注释入库后会和译文
    重复召回，还会让中文查询命中英文片段。
    """
    lines: list[str] = []
    fence: str | None = None
    in_comment = False
    for line in text.splitlines(keepends=True):
        if fence is not None:
            lines.append(line)
            if line.strip().startswith(fence):
                fence = None
            continue
        cleaned, in_comment = _strip_line_comments(line, in_comment)
        lines.append(cleaned)
        if not in_comment and (opened := _MD_FENCE.match(cleaned)):
            fence = opened.group(1)
    return "".join(lines)


def _strip_line_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    """去掉一行里的 HTML 注释，返回清理后的行与行尾是否仍在注释里。"""
    body = line.rstrip("\r\n")
    ending = line[len(body) :]
    kept: list[str] = []
    index = 0
    while True:
        if in_comment:
            end = body.find("-->", index)
            if end == -1:
                return "".join(kept) + ending, True
            index = end + 3
            in_comment = False
            continue
        start = body.find("<!--", index)
        if start == -1:
            kept.append(body[index:])
            return "".join(kept) + ending, False
        kept.append(body[index:start])
        index = start + 4
        in_comment = True


def _parse_markdown(path: Path) -> ParsedDoc:
    text = _strip_html_comments(_read_text(path))
    _check_text_size(text)
    return _parse_markdown_text(text)


@dataclass
class _MarkdownState:
    """轻量 Markdown 状态机：标题、列表、表格、段落；不追求完整语法。"""

    blocks: list[Block] = field(default_factory=list)
    paragraph: list[str] = field(default_factory=list)
    table: list[str] = field(default_factory=list)
    code: list[str] = field(default_factory=list)
    fence: str | None = None

    def add_line(self, line: str) -> None:
        if self.fence is not None:
            self._inside_fence(line)
            return
        fence = _MD_FENCE.match(line)
        if fence:
            self._flush_paragraph()
            self._flush_table()
            self.fence = fence.group(1)
            return
        if not line.strip():
            self._flush_paragraph()
            self._flush_table()
            return
        if self._add_heading(line) or self._add_table_row(line) or self._add_list_item(line):
            return
        self.paragraph.append(_clean_inline(line))

    def finish(self) -> None:
        self._flush_paragraph()
        self._flush_table()
        self._flush_code()

    def _inside_fence(self, line: str) -> None:
        if line.strip().startswith(self.fence or ""):
            self._flush_code()
            self.fence = None
        else:
            self.code.append(line)

    def _add_heading(self, line: str) -> bool:
        heading = _MD_HEADING.match(line)
        if not heading:
            return False
        self._flush_paragraph()
        self._flush_table()
        self.blocks.append(
            Block(
                kind="heading",
                text=_clean_inline(heading.group(2)),
                level=len(heading.group(1)),
            )
        )
        return True

    def _add_table_row(self, line: str) -> bool:
        if not line.lstrip().startswith("|"):
            return False
        self._flush_paragraph()
        self.table.append(line.strip())
        return True

    def _add_list_item(self, line: str) -> bool:
        self._flush_table()
        item = _MD_LIST.match(line)
        if not item:
            return False
        self._flush_paragraph()
        self.blocks.append(Block(kind="list", text=_clean_inline(item.group(1))))
        return True

    def _flush_paragraph(self) -> None:
        if self.paragraph:
            self.blocks.append(Block(kind="text", text="\n".join(self.paragraph)))
            self.paragraph.clear()

    def _flush_table(self) -> None:
        if self.table:
            self.blocks.append(Block(kind="table", text="\n".join(self.table)))
            self.table.clear()

    def _flush_code(self) -> None:
        if self.code:
            self.blocks.append(Block(kind="text", text="\n".join(self.code)))
            self.code.clear()


def _parse_markdown_text(text: str) -> ParsedDoc:
    state = _MarkdownState()
    for line in text.splitlines():
        state.add_line(line)
    state.finish()
    if not state.blocks:
        raise ParseError("没有解析出任何文本")
    return ParsedDoc(blocks=state.blocks)


# ---------------------------------------------------------------- CSV / HTML

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HTML_HEAD = re.compile(r"<head[^>]*>.*?</head>", re.I | re.S)
_HTML_DROP = re.compile(r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>", re.I | re.S)
_HTML_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HTML_HEADING = re.compile(r"<h([1-6])[^>]*>(.*?)</h\1>", re.I | re.S)
_HTML_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
_HTML_CELL = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.I | re.S)
_HTML_BLOCK = re.compile(
    r"</?(p|div|br|li|tr|h[1-6]|section|article|header|footer|table|ul|ol)[^>]*>",
    re.I,
)
_HTML_TAGS = re.compile(r"<[^>]+>")
_HTML_SPACES = re.compile(r"[ \t\u00a0]+")


def _strip_tags(text: str) -> str:
    return unescape(_HTML_TAGS.sub("", text)).strip()


def _html_row(match: re.Match[str]) -> str:
    cells = [_strip_tags(cell) for cell in _HTML_CELL.findall(match.group(1))]
    return "\n| " + " | ".join(cells) + " |\n"


def _html_to_markdown(text: str) -> str:
    """HTML → 近似 Markdown：保留标题和表格行，其余按块级标签断行。"""
    text = _HTML_COMMENT.sub("", text)
    # title 已单独提出来做一级标题；head 里剩下的 meta/link 不该进正文
    text = _HTML_HEAD.sub("\n", text)
    text = _HTML_DROP.sub("\n", text)
    text = _HTML_HEADING.sub(
        lambda match: (
            "\n\n" + "#" * int(match.group(1)) + " " + _strip_tags(match.group(2)) + "\n\n"
        ),
        text,
    )
    text = _HTML_ROW.sub(_html_row, text)
    text = _HTML_BLOCK.sub("\n\n", text)
    text = unescape(_HTML_TAGS.sub("", text))
    text = _HTML_SPACES.sub(" ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_html(path: Path) -> ParsedDoc:
    raw = _read_text(path)
    title_match = _HTML_TITLE.search(raw)
    title = _strip_tags(title_match.group(1)) if title_match else ""
    body = _html_to_markdown(raw)
    if title and f"# {title}" not in body:
        body = f"# {title}\n\n{body}"
    _check_text_size(body)
    return _parse_markdown_text(body)


def _parse_csv(path: Path) -> ParsedDoc:
    text = _read_text(path)
    _check_text_size(text)
    try:
        header, lines = _read_csv(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise ParseError(f"CSV 解析失败：{exc}") from exc
    if header is None or not lines:
        raise ParseError("CSV 没有数据行")
    # 首行当表头，分块时每段都会重复它，和 Excel 的 sheet 名同一个作用
    return ParsedDoc(blocks=[Block(kind="table", text="\n".join([path.stem, *lines]))])


def _read_csv(reader: Iterator[list[str]]) -> tuple[list[str] | None, list[str]]:
    """读表头与数据行；空行跳过，超行数直接拒绝。"""
    header: list[str] | None = None
    lines: list[str] = []
    count = 0
    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        if header is None:
            header = [cell.strip() or f"列{index + 1}" for index, cell in enumerate(row)]
            continue
        count += 1
        if count > settings.max_csv_rows:
            raise ParseError(f"CSV 超过 {settings.max_csv_rows} 行")
        line = _csv_row_text(header, row)
        if line:
            lines.append(line)
    return header, lines


def _csv_row_text(header: list[str], row: list[str]) -> str:
    """一行 CSV → `列名: 值; 列名: 值`，空值跳过。"""
    return "; ".join(
        f"{header[index]}: {cell.strip()}"
        for index, cell in enumerate(row)
        if index < len(header) and cell.strip()
    )

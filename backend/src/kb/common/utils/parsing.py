"""文档解析：统一成 Block 列表（IR），下游不关心原始格式。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from kb.common.config import settings

log = logging.getLogger(__name__)


class ParseError(Exception):
    """解析失败，消息直接展示给用户。"""


@dataclass
class Block:
    kind: str  # text | heading | table | list
    text: str
    page: int | None = None
    level: int = 0
    ocr: bool = False


@dataclass
class ParsedDoc:
    blocks: list[Block] = field(default_factory=list)
    page_count: int | None = None
    ocr_pages: int = 0


def parse_document(path: Path, mime: str, name: str) -> ParsedDoc:
    suffix = Path(name).suffix.lower()
    if suffix in {".xlsx", ".xlsm", ".xls"}:
        return _parse_excel(path, suffix)
    if suffix == ".docx":
        return _parse_docx(path)
    if suffix == ".pptx":
        return _parse_pptx(path)
    if suffix == ".pdf" and settings.pdf_parser == "docling":
        return _parse_docling(path, suffix)
    if suffix == ".pdf":
        return _parse_pdf(path)
    raise ParseError(f"不支持的文件类型：{suffix}")


# ---------------------------------------------------------------- PDF


def _parse_pdf(path: Path) -> ParsedDoc:
    """pypdf 只取文字层：快、无模型依赖、页码准确。

    需要版面/表格结构或扫描件 OCR 时，把 PDF_PARSER 切到 docling（见 5.1）。
    """
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ParseError(f"PDF 打开失败：{exc}") from exc
    if reader.is_encrypted:
        raise ParseError("PDF 已加密，请去掉密码后再上传")

    parsed = ParsedDoc(page_count=len(reader.pages))
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # 单页提取失败不阻断整篇
            text = ""
        for paragraph in _paragraphs(text):
            parsed.blocks.append(Block(kind="text", text=paragraph, page=index))

    if not parsed.blocks:
        raise ParseError("PDF 没有可提取的文字层，请把 PDF_PARSER 设为 docling 开启 OCR")
    return parsed


SENTENCE_END = "。！？；：.!?;:"
SHORT_LINE = 12
WRAP_RATIO = 0.6


def _paragraphs(text: str) -> list[str]:
    """把 PDF 的视觉行还原成段落。

    PDF 文本层只有视觉行，没有段落。全部拼成一串会让正文变成长墙，
    全按行切又会把一句被排版折断的话拆开。判据依次是：

    1. 空行 —— 段落边界
    2. 行尾是句末标点或冒号 —— 段落结束
    3. 行很短 —— 多半是小标题或字段名
    4. 该行没占满版心（短于本页最长行的 WRAP_RATIO）—— 排版换行，不是断句
    5. 其余视为续行，接上一段；中文直接相接，西文补空格
    """
    raw_lines = text.splitlines()
    longest = max((len(line.strip()) for line in raw_lines), default=0)
    merged: list[str] = []
    buf = ""

    for raw in raw_lines:
        line = raw.strip()
        if not line:
            buf = _flush(merged, buf)
            continue
        if not buf:
            buf = line
        elif buf[-1].isascii() and line[0].isascii():
            buf = f"{buf} {line}"
        else:
            buf = f"{buf}{line}"
        if _ends_paragraph(raw, line, longest):
            buf = _flush(merged, buf)
    _flush(merged, buf)
    return _merge_field_lines(merged)


def _flush(merged: list[str], buf: str) -> str:
    if buf.strip():
        merged.append(buf.strip())
    return ""


def _ends_paragraph(raw: str, line: str, longest: int) -> bool:
    if line[-1] in SENTENCE_END:
        return True
    if len(line) <= SHORT_LINE:
        return True
    return longest > 0 and len(line) < longest * WRAP_RATIO


def _merge_field_lines(paragraphs: list[str]) -> list[str]:
    """把连续的短行并成一组，组内用换行分隔。

    简历的联系方式、日期这类是并列字段，逐行成段会变成一堆空行；
    它们该像表格一样紧贴。以标点结尾的段落是真段落，不参与合并。
    """
    merged: list[str] = []
    group: list[str] = []
    for text in paragraphs:
        if len(text) <= SHORT_LINE * 2 and text[-1] not in SENTENCE_END:
            group.append(text)
            continue
        _flush_group(merged, group)
        merged.append(text)
    _flush_group(merged, group)
    return merged


def _flush_group(merged: list[str], group: list[str]) -> None:
    if len(group) == 1:
        merged.append(group[0])
    elif group:
        merged.append("\n".join(group))
    group.clear()


# ---------------------------------------------------------------- PPT


def _parse_pptx(path: Path) -> ParsedDoc:
    from pptx import Presentation

    try:
        prs = Presentation(str(path))
    except Exception as exc:
        raise ParseError(f"PPT 打开失败：{exc}") from exc

    parsed = ParsedDoc(page_count=len(prs.slides))
    for index, slide in enumerate(prs.slides, start=1):
        title_shape = slide.shapes.title
        title = (title_shape.text or "").strip() if title_shape is not None else ""
        if title:
            parsed.blocks.append(Block(kind="heading", text=title, page=index, level=1))

        for shape in slide.shapes:
            if title_shape is not None and shape.shape_id == title_shape.shape_id:
                continue
            if getattr(shape, "has_table", False):
                rows = [
                    "| " + " | ".join(cell.text.strip() for cell in row.cells) + " |"
                    for row in shape.table.rows
                ]
                if rows:
                    divider = "|" + "---|" * (rows[0].count("|") - 1)
                    parsed.blocks.append(
                        Block(
                            kind="table",
                            text="\n".join([rows[0], divider, *rows[1:]]),
                            page=index,
                        )
                    )
            elif getattr(shape, "has_text_frame", False):
                for paragraph in shape.text_frame.paragraphs:
                    line = paragraph.text.strip()
                    if line:
                        parsed.blocks.append(Block(kind="text", text=line, page=index))

    if not parsed.blocks:
        raise ParseError("PPT 没有解析出文字")
    return parsed


# ---------------------------------------------------------------- Word


def _parse_docx(path: Path) -> ParsedDoc:
    """Word 自带标题样式，比 docling 的纯文本输出更能保住结构。"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    parsed = ParsedDoc()
    for element in document.iter_inner_content():
        if isinstance(element, Paragraph):
            text = element.text.strip()
            if not text:
                continue
            style = (element.style.name or "").lower()
            if style.startswith("heading"):
                digits = "".join(ch for ch in style if ch.isdigit())
                parsed.blocks.append(
                    Block(kind="heading", text=text, level=int(digits) if digits else 1)
                )
            elif style == "title":
                parsed.blocks.append(Block(kind="heading", text=text, level=1))
            else:
                parsed.blocks.append(Block(kind="text", text=text))
        elif isinstance(element, Table):
            rows = []
            for row in element.rows:
                rows.append("| " + " | ".join(cell.text.strip() for cell in row.cells) + " |")
            if rows:
                header = rows[0]
                divider = "|" + "---|" * (header.count("|") - 1)
                parsed.blocks.append(
                    Block(kind="table", text="\n".join([header, divider, *rows[1:]]))
                )
        if len(parsed.blocks) > settings.max_docx_blocks:
            raise ParseError(f"超过 {settings.max_docx_blocks} 个内容块")
    if not parsed.blocks:
        raise ParseError("没有解析出任何文本")
    return parsed


# ---------------------------------------------------------------- Excel


def _parse_excel(path: Path, suffix: str) -> ParsedDoc:
    """Excel 不走 docling：按 sheet/表头/行结构化，才能回答"某列某行的值"。"""
    from openpyxl import load_workbook

    if suffix == ".xls":
        raise ParseError("不支持 .xls，请另存为 .xlsx 后重新上传")

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = wb.worksheets
        if len(sheets) > settings.max_excel_sheets:
            raise ParseError(f"超过 {settings.max_excel_sheets} 个 sheet")

        doc = ParsedDoc(page_count=len(sheets))
        for ws in sheets:
            rows_iter = ws.iter_rows(values_only=True)
            try:
                first = next(rows_iter)
            except StopIteration:
                continue

            header = [
                str(cell).strip() if cell not in (None, "") else f"列{idx + 1}"
                for idx, cell in enumerate(first)
            ]
            lines = [f"{ws.title}"]
            count = 0
            for row in rows_iter:
                if row is None or all(cell is None for cell in row):
                    continue
                count += 1
                if count > settings.max_excel_rows:
                    raise ParseError(f"sheet「{ws.title}」超过 {settings.max_excel_rows} 行")
                parts = [
                    f"{header[i]}: {value}"
                    for i, value in enumerate(row)
                    if i < len(header) and value not in (None, "")
                ]
                if parts:
                    lines.append("; ".join(parts))

            if len(lines) > 1:
                doc.blocks.append(
                    Block(kind="table", text="\n".join(lines), page=None, level=0)
                )
        return doc
    finally:
        wb.close()


# ---------------------------------------------------------------- docling


def _parse_docling(path: Path, suffix: str) -> ParsedDoc:
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 docling 依赖，请执行 uv sync") from exc

    pipeline = PdfPipelineOptions()
    pipeline.do_table_structure = True
    pipeline.do_ocr = settings.ocr_enabled
    if settings.ocr_enabled:
        try:  # RapidOCR：onnx，无 torch，中文够用
            from docling.datamodel.pipeline_options import RapidOcrOptions

            pipeline.ocr_options = RapidOcrOptions()
        except Exception:  # 版本不支持时用 docling 默认引擎
            log.warning("当前 docling 不支持 RapidOCR，回退默认 OCR 引擎")

    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline),
        }
    )

    try:
        result = converter.convert(str(path))
    except Exception as exc:
        raise ParseError(f"文档解析失败：{exc}") from exc

    doc = result.document
    pages = getattr(doc, "pages", None)
    parsed = ParsedDoc(page_count=len(pages) if pages else None)

    page_chars: dict[int, int] = {}
    for item, level in doc.iterate_items():
        label = str(getattr(item, "label", "")).lower()
        page = _page_of(item)
        if label in {"page_header", "page_footer"}:
            continue

        if label == "table":
            try:
                text = item.export_to_markdown()
            except Exception:
                text = getattr(item, "text", "")
            blocks = [Block(kind="table", text=text, page=page)]
        else:
            text = (getattr(item, "text", "") or "").strip()
            if not text:
                continue
            kind = "heading" if "header" in label or "title" in label else "text"
            blocks = [Block(kind=kind, text=text, page=page, level=level)]

        for block in blocks:
            if page is not None:
                page_chars[page] = page_chars.get(page, 0) + len(block.text)
            parsed.blocks.append(block)

    if not parsed.blocks:
        raise ParseError("没有解析出任何文本，可能是空文件或加密文件")

    # 页级 OCR 判定：文字极少的页视为扫描页，并标记该页的块
    low_pages = {page for page, chars in page_chars.items() if chars < 20}
    parsed.ocr_pages = len(low_pages)
    for block in parsed.blocks:
        if block.page in low_pages:
            block.ocr = True
    return parsed


def _page_of(item) -> int | None:
    prov = getattr(item, "prov", None) or []
    if prov:
        return getattr(prov[0], "page_no", None)
    return None


def count_pages(path: Path, suffix: str) -> int | None:
    """解析前的快速校验（不加载全文）。"""
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader

            return len(PdfReader(str(path)).pages)
        if suffix == ".pptx":
            from pptx import Presentation

            return len(Presentation(str(path)).slides)
    except Exception:
        return None
    return None


def blocks_to_markdown(blocks: list[Block]) -> str:
    """IR → markdown，供详情页展示。

    展示必须用文档本身的结构；chunks 是检索单元，带标题前缀和重叠，
    拿来拼正文会把同一句话印两遍。
    """
    parts: list[str] = []
    for block in blocks:
        text = block.text.strip()
        if not text:
            continue
        if block.kind == "heading":
            level = max(1, min(block.level or 1, 4))
            parts.append(f"{chr(35) * level} {text}")
        elif block.kind == "list":
            parts.append(f"- {text}")
        elif block.kind == "table":
            parts.append(text)
        else:
            # 段内换行是并列字段，用 markdown 硬换行保持紧贴
            parts.append(text.replace("\n", "  \n"))
    return "\n\n".join(parts)


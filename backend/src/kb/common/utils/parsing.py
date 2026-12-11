"""文档解析入口：按扩展名分发到各格式解析器，统一产出 IR。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol, cast

from kb.common.config import settings
from kb.common.utils.ir import Block, ParsedDoc, ParseError
from kb.common.utils.pdf import parse_pdf
from kb.common.utils.text_parsing import TEXT_SUFFIXES, parse_text_document

log = logging.getLogger(__name__)

# 扩展名是「能进来」的唯一判据；真正的格式判断交给各解析器，
# 不在 service 里再维护一份，避免两处清单漂移。
SUPPORTED_SUFFIX = {".pdf", ".docx", ".pptx", ".xlsx", ".xlsm"} | TEXT_SUFFIXES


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
        return parse_pdf(path)
    if suffix in TEXT_SUFFIXES:
        return parse_text_document(path, suffix)
    raise ParseError(f"不支持的文件类型：{suffix}")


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
            # python-docx 对缺少样式定义的段落会给 None，不能直接取 .name
            style_name = element.style.name if element.style is not None else None
            style = (style_name or "").lower()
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
                doc.blocks.append(Block(kind="table", text="\n".join(lines), page=None, level=0))
        return doc
    finally:
        wb.close()


# ---------------------------------------------------------------- docling


class _MarkdownTable(Protocol):
    """docling 的 table item 才实现这个导出方法。"""

    def export_to_markdown(self) -> str: ...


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
                # table item 才有该方法，docling 的 item 类型标注没有收窄
                text = cast(_MarkdownTable, item).export_to_markdown()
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


def _page_of(item: object) -> int | None:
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

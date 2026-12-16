"""文档解析入口：按扩展名分发到各格式解析器，统一产出 IR。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from kb.common.config import settings
from kb.common.utils.ir import Block, ParsedDoc, ParseError
from kb.common.utils.pdf import OCR_TEXT_MIN, OcrFallback, parse_pdf
from kb.common.utils.text_parsing import TEXT_SUFFIXES, parse_text_document

if TYPE_CHECKING:
    from pypdf import PdfReader

log = logging.getLogger(__name__)

# 扩展名是「能进来」的唯一判据；真正的格式判断交给各解析器，
# 不在 service 里再维护一份，避免两处清单漂移。
SUPPORTED_SUFFIX = {".pdf", ".docx", ".pptx", ".xlsx", ".xlsm"} | TEXT_SUFFIXES


def parse_document(path: Path, name: str) -> ParsedDoc:
    """把上传文件解析成统一 IR；按文件名后缀分发，解析不出内容抛 ParseError。"""
    suffix = Path(name).suffix.lower()
    if suffix in {".xlsx", ".xlsm", ".xls"}:
        return _parse_excel(path, suffix)
    if suffix == ".docx":
        return _parse_docx(path)
    if suffix == ".pptx":
        return _parse_pptx(path)
    if suffix == ".pdf" and settings.pdf_parser == "docling":
        return _parse_docling(path)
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
            paragraph_style = element.style
            style_name = paragraph_style.name if paragraph_style is not None else None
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


@runtime_checkable
class _MarkdownTable(Protocol):
    """docling 的 table item 才实现这个导出方法。"""

    def export_to_markdown(self) -> str: ...


def _table_markdown(item: Any) -> str:
    """表格导出 markdown；不是表格或导出失败就退回纯文本内容。"""
    if isinstance(item, _MarkdownTable):
        try:
            return item.export_to_markdown()
        except Exception as exc:  # 单张表导出失败不能拖垮整篇解析，但表格内容会退化成纯文本
            log.warning("表格导出失败，回退纯文本：%s", exc)
    return getattr(item, "text", "")


# docling 在一页只认出这么点字，基本是版面模型把整页正文判成了图片；
# 高于它说明版面至少当文字处理了，再整页 OCR 只会让扫描件的识别成本翻倍。
DOCLING_LOW_PAGE_CHARS = 200


def _parse_docling(path: Path) -> ParsedDoc:
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:  # pragma: no cover
        raise ParseError("缺少 docling 依赖，请执行 uv sync") from exc

    # noinspection argument-list
    pipeline = PdfPipelineOptions()
    pipeline.do_table_structure = True
    pipeline.do_ocr = settings.ocr_enabled
    if settings.ocr_enabled:
        # noinspection broad-exception
        try:  # RapidOCR：onnx，无 torch，中文够用
            from docling.datamodel.pipeline_options import RapidOcrOptions

            # noinspection argument-list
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
    # pages 是 dict[int, PageItem]；老版本或空文档可能拿不到，按未知页数处理
    pages: dict[int, Any] = getattr(doc, "pages", None) or {}
    parsed = ParsedDoc(page_count=len(pages) or None)

    for item, level in doc.iterate_items():
        label = str(getattr(item, "label", "")).lower()
        page = _page_of(item)
        if label in {"page_header", "page_footer"}:
            continue

        if label == "table":
            blocks = [Block(kind="table", text=_table_markdown(item), page=page)]
        else:
            text = (getattr(item, "text", "") or "").strip()
            if not text:
                continue
            kind = "heading" if "header" in label or "title" in label else "text"
            blocks = [Block(kind=kind, text=text, page=page, level=level)]

        parsed.blocks.extend(blocks)

    # docling 会把整页截图判成图片，OCR 只认出零星几行；没有文字层的页补一次整页 OCR
    _recover_textless_pages(path, parsed)

    if not parsed.blocks:
        raise ParseError("没有解析出任何文本，可能是空文件或加密文件")

    _mark_ocr_pages(parsed)
    return parsed


def _mark_ocr_pages(parsed: ParsedDoc) -> None:
    """页级判定：文字极少的页视为扫描页，标出该页块并统计 OCR 页数。"""
    page_chars: dict[int, int] = {}
    for block in parsed.blocks:
        if block.page is not None:
            page_chars[block.page] = page_chars.get(block.page, 0) + len(block.text)
    low_pages = {page for page, chars in page_chars.items() if chars < OCR_TEXT_MIN}
    for block in parsed.blocks:
        if block.page in low_pages:
            block.ocr = True
    parsed.ocr_pages = len({block.page for block in parsed.blocks if block.ocr})


def _recover_textless_pages(path: Path, parsed: ParsedDoc) -> None:
    """没有文字层的页整页重新 OCR。

    docling 的正文来自版面模型：整页截图 / 扫描件会被判成一块图片，只吐出零星几行。
    这类页（文字层低于 OCR_TEXT_MIN、docling 认字少于 DOCLING_LOW_PAGE_CHARS）
    用 pypdfium2 渲染整页后交给 RapidOCR，识别出的字数更多才替换该页结果；
    有文字层的页不动，保留 docling 的版面与表格结构。
    """
    if not settings.ocr_enabled:
        return
    reader = _open_pdf(path)
    if reader is None:
        return
    ocr = OcrFallback(path)
    recovered: dict[int, list[Block]] = {}
    try:
        for page_no, page in enumerate(reader.pages, start=1):
            blocks = _ocr_page_if_missing(page, page_no, parsed, ocr)
            if blocks:
                recovered[page_no] = blocks
    finally:
        ocr.close()
    if recovered:
        _replace_pages(parsed.blocks, recovered)


def _open_pdf(path: Path) -> PdfReader | None:
    """打开 PDF 读文字层；打不开只记日志，让补页跳过。"""
    try:
        from pypdf import PdfReader

        return PdfReader(str(path))
    except Exception as exc:  # noqa: BLE001 —— 补页失败不能吞掉 docling 已有的结果
        log.warning("读取 PDF 文字层失败，跳过 OCR 补页：%s", exc)
        return None


def _ocr_page_if_missing(
    page: Any, page_no: int, parsed: ParsedDoc, ocr: OcrFallback
) -> list[Block] | None:
    """docling 几乎没读出正文的页做整页 OCR；不值得补时返回 None。"""
    if len(_text_layer(page)) >= OCR_TEXT_MIN:
        return None
    current = _page_chars(parsed.blocks, page_no)
    if current >= DOCLING_LOW_PAGE_CHARS:
        return None
    blocks = ocr.page(page_no)
    recognized = sum(len(block.text) for block in blocks)
    if recognized <= current:
        return None
    log.info(
        "第 %d 页没有文字层，docling 只认出 %d 字，整页 OCR 补回 %d 字",
        page_no,
        current,
        recognized,
    )
    return blocks


def _text_layer(page: Any) -> str:
    """单页可提取的文字；取不到按无文字处理，交给 OCR 判断。"""
    # noinspection broad-exception
    try:
        return (page.extract_text() or "").strip()
    except Exception:  # noqa: BLE001 —— 取不到文字层按无文字处理
        return ""


def _page_chars(blocks: list[Block], page: int) -> int:
    """某一页现有的正文字数，用来判断 OCR 结果是否更完整。"""
    return sum(len(block.text) for block in blocks if block.page == page)


def _replace_pages(blocks: list[Block], pages: dict[int, list[Block]]) -> None:
    """按页替换块并保持文档顺序；没有页码的块放最后。"""
    kept = [block for block in blocks if block.page not in pages]
    merged = kept + [block for page_blocks in pages.values() for block in page_blocks]
    merged.sort(key=lambda block: (block.page is None, block.page or 0))
    blocks[:] = merged


def _page_of(item: object) -> int | None:
    prov = getattr(item, "prov", None) or []
    if prov:
        return getattr(prov[0], "page_no", None)
    return None


def count_pages(path: Path, suffix: str) -> int | None:
    """解析前的快速校验（不加载全文）。"""
    # noinspection broad-exception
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

"""PDF 解析：pypdf 取文字层，图片型 / 扫描件页逐页 OCR。"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from kb.common.config import settings
from kb.common.utils.ir import Block, ParsedDoc, ParseError

log = logging.getLogger(__name__)

OCR_TEXT_MIN = 20  # 一页文字少于这个数，视为没有文字层
OCR_RENDER_SCALE = 2.0  # 72dpi × 2 = 144dpi：够识别，又不至于把整页放大到几千万像素
PADDING_SPACES = re.compile(r"[ ]{2,}")  # layout 模式用空格对齐列，压回单空格


def parse_pdf(path: Path) -> ParsedDoc:
    """pypdf 只取文字层：快、无模型依赖、页码准确。

    图片型 / 扫描件的页面没有文字层，逐页渲染后走 OCR；不整篇交给 docling：
    版面模型会把成块的表单区域判成图片，反而漏掉正文（实测只认出 5 行）。
    需要版面/表格结构时再切 PDF_PARSER=docling（见 5.1）。

    取文字用 layout 模式：默认模式按内容流顺序输出，简历 / 报告这类用绝对定位
    排版的 PDF 会先吐出所有小标题再吐正文，导致「教育经历」下面是空的、
    学校那行跑到别的小节里去。layout 模式按视觉位置还原行序。
    """
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ParseError(f"PDF 打开失败：{exc}") from exc
    if reader.is_encrypted:
        raise ParseError("PDF 已加密，请去掉密码后再上传")

    parsed = ParsedDoc(page_count=len(reader.pages))
    ocr = _OcrFallback(path)
    try:
        for index, page in enumerate(reader.pages, start=1):
            text = _collapse_padding(_page_text(page, index))
            blocks = [Block(kind="text", text=t, page=index) for t in _paragraphs(text)]
            if sum(len(block.text) for block in blocks) < OCR_TEXT_MIN:
                ocr_blocks = ocr.page(index)
                if ocr_blocks:
                    blocks = ocr_blocks
                    parsed.ocr_pages += 1
            parsed.blocks.extend(blocks)
    finally:
        ocr.close()

    if not parsed.blocks:
        raise ParseError(
            "PDF 没有可提取的文字层，OCR 也没认出内容：请确认 OCR_ENABLED 为 true、"
            "已 uv sync --extra ocr，或扫描件本身清晰、不是空白页"
        )
    return parsed


def _collapse_padding(text: str) -> str:
    """把 layout 模式的列对齐空格压回单空格，保留空行分隔的段落边界。"""
    return "\n".join(PADDING_SPACES.sub(" ", line).strip() for line in text.splitlines())


def _page_text(page: Any, page_no: int) -> str:
    """单页文字：优先按视觉位置还原行序，不支持时退回内容流顺序。"""
    try:
        return page.extract_text(extraction_mode="layout") or ""
    except Exception:  # noqa: BLE001 —— 布局模式失败不能吞掉整页文字
        log.warning("第 %s 页按 layout 取文失败，退回默认模式", page_no)
        try:
            return page.extract_text() or ""
        except Exception:  # 单页提取失败不阻断整篇
            return ""


class _OcrFallback:
    """图片页 OCR：pypdfium2 渲染 + RapidOCR 识别。

    只在单页文字过少时调用，引擎与 PDF 句柄都懒加载，有文字层的文档不碰这些依赖。
    单页识别异常退化成「这页没有文字」并只警告一次，不阻断整篇。
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._engine: Any = None
        self._pdf: Any = None
        self._broken = not settings.ocr_enabled

    def page(self, page_no: int) -> list[Block]:
        """第 page_no 页（从 1 开始）的 OCR 结果；失败返回空列表。"""
        if self._broken:
            return []
        try:
            result = self._run(page_no)
        except Exception as exc:  # noqa: BLE001 —— 单页 OCR 失败不阻断整篇
            self._broken = True
            log.warning("第 %s 页 OCR 失败，按无文字处理：%s", page_no, exc)
            return []
        if result is None or not result.txts:
            return []
        lines = "\n".join(_ocr_rows(result.boxes, result.txts))
        return [
            Block(kind="text", text=paragraph, page=page_no, ocr=True)
            for paragraph in _paragraphs(lines)
        ]

    def _run(self, page_no: int) -> Any:
        if self._engine is None:
            from rapidocr import RapidOCR

            self._engine = RapidOCR()
        if self._pdf is None:
            import pypdfium2 as pdfium

            self._pdf = pdfium.PdfDocument(str(self._path))
        image = self._pdf[page_no - 1].render(scale=OCR_RENDER_SCALE).to_numpy()
        return self._engine(image)

    def close(self) -> None:
        if self._pdf is not None:
            self._pdf.close()


def _ocr_rows(boxes: Any, texts: list[str]) -> list[str]:
    """把 OCR 的文本框按纵坐标拼回视觉行。

    表格一行里的几个单元格纵坐标几乎相同，各占一段会让「节点名称 / 操作人 /
    审批时间」这种行被拆散；同行的单元格按横坐标用空格连起来。
    """
    if not texts:
        return []
    heights = [float(box[:, 1].max() - box[:, 1].min()) for box in boxes]
    tolerance = max(1.0, sorted(heights)[len(heights) // 2] * 0.5)
    items = sorted(
        (
            float((box[:, 1].min() + box[:, 1].max()) / 2),
            float(box[:, 0].min()),
            text,
        )
        for box, text in zip(boxes, texts, strict=True)
    )
    rows: list[list[tuple[float, float, str]]] = []
    for item in items:
        if rows and item[0] - rows[-1][0][0] <= tolerance:
            rows[-1].append(item)
        else:
            rows.append([item])
    return [" ".join(text for _, _, text in sorted(row, key=lambda cell: cell[1])) for row in rows]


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

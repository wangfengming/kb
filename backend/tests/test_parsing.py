from docx import Document
from docx.oxml.ns import qn
from openpyxl import Workbook

from kb.common.utils.parsing import parse_document


def test_excel_rows_become_structured_text(tmp_path):
    path = tmp_path / "销售.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Q3"
    ws.append(["区域", "销售额"])
    ws.append(["华北", 1200])
    ws.append(["华东", 980])
    wb.save(path)

    parsed = parse_document(path, "application/vnd.ms-excel", path.name)
    assert parsed.page_count == 1
    text = parsed.blocks[0].text
    assert "区域: 华北" in text
    assert "销售额: 1200" in text


def test_docx_without_default_style_still_parses(tmp_path):
    """非 Word 生成的 docx 可能没有默认段落样式，此时 paragraph.style 是 None。"""
    doc = Document()
    doc.add_paragraph("没有默认样式的段落")
    for style in doc.styles.element.findall(qn("w:style")):
        style.attrib.pop(qn("w:default"), None)
    path = tmp_path / "no-default-style.docx"
    doc.save(path)

    parsed = parse_document(path, "", path.name)

    assert [block.text for block in parsed.blocks] == ["没有默认样式的段落"]

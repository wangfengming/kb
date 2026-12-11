import pytest
from docx import Document
from docx.oxml.ns import qn
from openpyxl import Workbook

from kb.common.config import settings
from kb.common.utils.ir import ParseError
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


def test_markdown_keeps_headings_lists_and_tables(tmp_path):
    path = tmp_path / "差旅制度.md"
    path.write_text(
        "# 差旅\n\n## 住宿\n\n- 一线城市 800\n\n| 城市 | 标准 |\n| --- | --- |\n| 北京 | 800 |\n",
        encoding="utf-8",
    )

    parsed = parse_document(path, "text/markdown", path.name)

    assert [block.kind for block in parsed.blocks] == ["heading", "heading", "list", "table"]
    assert parsed.blocks[0].text == "差旅"
    assert parsed.blocks[0].level == 1
    assert parsed.blocks[1].level == 2
    assert "北京 | 800" in parsed.blocks[-1].text


def test_markdown_drops_html_comments_but_keeps_fenced_code(tmp_path):
    path = tmp_path / "k8s.md"
    path.write_text(
        "<!--\n## Services in Kubernetes\n\nThe Service API ...\n-->\n\n"
        "## Kubernetes 中的 Service\n\nService API 是 Kubernetes 的组成部分。<!-- 行内注释 -->\n\n"
        "```\n<!-- 代码里的注释要保留 -->\n```\n"
        "~~~\n<!-- 波浪线代码块里的注释也要保留 -->\n~~~\n",
        encoding="utf-8",
    )

    parsed = parse_document(path, "text/markdown", path.name)
    text = "\n".join(block.text for block in parsed.blocks)

    assert "Services in Kubernetes" not in text
    assert "Kubernetes 中的 Service" in text
    assert "行内注释" not in text
    assert "代码里的注释要保留" in text
    assert "波浪线代码块里的注释也要保留" in text


def test_markdown_drops_comment_that_contains_fence(tmp_path):
    path = tmp_path / "mixed.md"
    path.write_text(
        "<!--\nEnglish before\n```yaml\nkey: value\n```\nEnglish after\n-->\n\n# 中文标题\n",
        encoding="utf-8",
    )

    parsed = parse_document(path, "text/markdown", path.name)
    text = "\n".join(block.text for block in parsed.blocks)

    assert "English before" not in text
    assert "key: value" not in text
    assert "English after" not in text
    assert "中文标题" in text


def test_txt_splits_paragraphs_and_supports_gb18030(tmp_path):
    path = tmp_path / "说明.txt"
    path.write_bytes("第一段\n\n第二段\n".encode("gb18030"))

    parsed = parse_document(path, "text/plain", path.name)

    assert [block.text for block in parsed.blocks] == ["第一段", "第二段"]


def test_txt_supports_utf16_bom(tmp_path):
    path = tmp_path / "说明-utf16.txt"
    path.write_bytes("第一段\n\n第二段\n".encode("utf-16"))

    parsed = parse_document(path, "text/plain", path.name)

    assert [block.text for block in parsed.blocks] == ["第一段", "第二段"]


def test_csv_rows_become_structured_text(tmp_path):
    path = tmp_path / "销售.csv"
    path.write_text("区域,销售额\n华北,1200\n华东,980\n", encoding="utf-8")

    parsed = parse_document(path, "text/csv", path.name)

    text = parsed.blocks[0].text
    assert "区域: 华北" in text
    assert "销售额: 1200" in text


def test_html_drops_script_and_keeps_heading(tmp_path):
    path = tmp_path / "制度.html"
    path.write_text(
        "<html><head><title>差旅制度</title></head><body>"
        "<h1>住宿标准</h1><p>一线城市 800 元</p>"
        "<script>alert('x')</script></body></html>",
        encoding="utf-8",
    )

    parsed = parse_document(path, "text/html", path.name)
    text = "\n".join(block.text for block in parsed.blocks)

    assert "住宿标准" in text
    assert "一线城市 800 元" in text
    assert "alert" not in text
    # title 只应作为一级标题出现一次，不能又从 head 正文里重复一遍
    assert [block.text for block in parsed.blocks].count("差旅制度") == 1


def test_text_file_is_rejected_by_byte_size_before_read(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "max_text_bytes", 8)
    path = tmp_path / "大文本.txt"
    path.write_text("超过八个字节的文本", encoding="utf-8")

    with pytest.raises(ParseError, match="文本文件超过"):
        parse_document(path, "text/plain", path.name)

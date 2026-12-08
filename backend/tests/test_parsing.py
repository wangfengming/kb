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


import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kb.common.utils.pdf import _ocr_rows, parse_pdf


def _write_two_line_pdf(path) -> None:
    """写两行文字的 PDF：内容流先画下面那行，视觉顺序应当是上面那行在前。"""
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 12 Tf 20 60 Td (Lower line of the page) Tj ET\n"
        b"BT /F1 12 Tf 20 240 Td (Upper line of the page) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(str(path))


def test_pdf_text_follows_visual_order(tmp_path):
    path = tmp_path / "order.pdf"
    _write_two_line_pdf(path)

    parsed = parse_pdf(path)

    lines = [line for block in parsed.blocks for line in block.text.splitlines()]
    assert lines == ["Upper line of the page", "Lower line of the page"]


def test_ocr_rows_merge_cells_of_the_same_row():
    np = pytest.importorskip("numpy")
    boxes = np.array(
        [
            [[0, 0], [10, 0], [10, 10], [0, 10]],
            [[20, 0], [30, 0], [30, 10], [20, 10]],
            [[0, 20], [10, 20], [10, 30], [0, 30]],
        ]
    )

    rows = _ocr_rows(boxes, ["节点名称", "操作人", "申请人"])

    assert rows == ["节点名称 操作人", "申请人"]

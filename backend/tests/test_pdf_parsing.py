import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kb.common.utils import parsing
from kb.common.utils.ir import Block, ParsedDoc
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


def _write_blank_pdf(path) -> None:
    """没有文字层的空页：模拟整页截图 / 扫描件的文字层状态。"""
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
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


class _StubOcr:
    """替身：记录被 OCR 的页，并返回一段固定长度的正文。"""

    def __init__(self, _path) -> None:
        self.calls: list[int] = []

    def page(self, page_no: int) -> list[Block]:
        self.calls.append(page_no)
        return [Block(kind="text", text="整页 OCR 正文" * 10, page=page_no, ocr=True)]

    def close(self) -> None:
        pass


def _stub_ocr(monkeypatch) -> list[_StubOcr]:
    """替换 OCR 实现并返回创建过的替身，方便断言哪些页真的走了 OCR。"""
    created: list[_StubOcr] = []

    def factory(path):
        stub = _StubOcr(path)
        created.append(stub)
        return stub

    monkeypatch.setattr(parsing.settings, "ocr_enabled", True)
    monkeypatch.setattr(parsing, "OcrFallback", factory)
    return created


def test_docling_textless_page_is_replaced_by_full_page_ocr(tmp_path, monkeypatch):
    """docling 把整页截图判成图片时只剩零星几行，要用整页 OCR 补回正文。"""
    path = tmp_path / "scan.pdf"
    _write_blank_pdf(path)
    parsed = ParsedDoc(page_count=1, blocks=[Block(kind="heading", text="零星几行", page=1)])
    created = _stub_ocr(monkeypatch)

    parsing._recover_textless_pages(path, parsed)

    assert created[0].calls == [1]
    assert [block.text for block in parsed.blocks] == ["整页 OCR 正文" * 10]
    assert parsed.blocks[0].ocr is True


def test_docling_page_with_text_layer_keeps_layout_result(tmp_path, monkeypatch):
    """有文字层的页保留 docling 的版面结果，不做重复 OCR。"""
    path = tmp_path / "text.pdf"
    _write_two_line_pdf(path)
    parsed = ParsedDoc(page_count=1, blocks=[Block(kind="text", text="版面结果", page=1)])
    created = _stub_ocr(monkeypatch)

    parsing._recover_textless_pages(path, parsed)

    assert created[0].calls == []
    assert [block.text for block in parsed.blocks] == ["版面结果"]


def test_docling_page_with_enough_recognized_text_skips_ocr(tmp_path, monkeypatch):
    """docling 已经认出一页正文时不再整页 OCR，避免大文档把识别成本翻倍。"""
    path = tmp_path / "scan.pdf"
    _write_blank_pdf(path)
    parsed = ParsedDoc(page_count=1, blocks=[Block(kind="text", text="正" * 300, page=1)])
    created = _stub_ocr(monkeypatch)

    parsing._recover_textless_pages(path, parsed)

    assert created[0].calls == []
    assert parsed.blocks[0].text == "正" * 300

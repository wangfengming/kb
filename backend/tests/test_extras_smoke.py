"""可选依赖真跑冒烟：extra 装上了但上游 API 变了，要在 CI 里失败，而不是等线上扫描件。

默认开发环境没装 ocr / heavy 时逐条跳过；跑 scripts/check-backend.sh 或 CI 才会真正执行。
"""

import pytest


def test_rapidocr_engine_runs_on_blank_image() -> None:
    pytest.importorskip("rapidocr")
    pytest.importorskip("pypdfium2")
    np = pytest.importorskip("numpy")

    from rapidocr import RapidOCR

    engine = RapidOCR()
    result = engine(np.full((96, 96, 3), 255, dtype=np.uint8))

    assert hasattr(result, "txts")


def test_docling_converter_builds_with_the_parser_options() -> None:
    """按 _parse_docling 的构造方式试装一次：不 convert，也就不下载版面模型。"""
    pytest.importorskip("docling")
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=PdfPipelineOptions())}
    )

    assert converter is not None

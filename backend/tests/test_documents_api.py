"""原文件接口：内联预览只对浏览器能安全渲染的类型开放。"""

from pathlib import Path

from kb.documents.api import _preview_media


def test_pdf_previews_inline():
    assert _preview_media(Path("abc.pdf"), "application/pdf") == ("application/pdf", "inline")


def test_html_uploads_are_downloaded_instead_of_executed():
    """HTML 在站点同源下内联会执行脚本，必须按下载返回。"""
    assert _preview_media(Path("abc.html"), "text/html") == ("text/html", "attachment")


def test_unknown_type_falls_back_to_octet_stream():
    assert _preview_media(Path("abc.docx"), None) == (
        "application/octet-stream",
        "attachment",
    )

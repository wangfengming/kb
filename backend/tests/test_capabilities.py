"""可选依赖探测：缺 extra 要在启动时就标明降级，而不是等第一份扫描件失败。"""

import logging

from kb.common import capabilities
from kb.common.config import settings


def _patch_installed(monkeypatch, installed: bool) -> None:
    monkeypatch.setattr(capabilities, "is_installed", lambda module: installed)


def test_ocr_missing_extra_is_degraded(monkeypatch) -> None:
    _patch_installed(monkeypatch, False)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")

    caps = capabilities.inspect()

    assert [cap.name for cap in caps] == ["OCR", "PDF 解析"]
    assert caps[0].is_degraded
    assert "rapidocr" in caps[0].status


def test_installed_ocr_is_reported_but_not_degraded(monkeypatch) -> None:
    _patch_installed(monkeypatch, True)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")

    caps = capabilities.inspect()

    assert caps[0].status == "已安装"
    assert not any(cap.is_degraded for cap in caps)


def test_docling_missing_heavy_is_degraded(monkeypatch) -> None:
    _patch_installed(monkeypatch, False)
    monkeypatch.setattr(settings, "pdf_parser", "docling")

    parser = capabilities.inspect()[1]

    assert parser.is_degraded
    assert "heavy" in parser.status


def test_unknown_parser_is_reported_as_degraded(monkeypatch) -> None:
    monkeypatch.setattr(settings, "pdf_parser", "doclig")

    parser = capabilities.inspect()[1]

    assert parser.is_degraded
    assert "doclig" in parser.status


def test_disabled_ocr_is_not_degraded(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ocr_enabled", False)
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")

    caps = capabilities.inspect()

    assert not caps[0].is_degraded
    assert "关闭" in caps[0].status


def test_degraded_capability_logs_warning(monkeypatch, caplog) -> None:
    _patch_installed(monkeypatch, False)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")

    with caplog.at_level(logging.INFO, logger="kb.common.capabilities"):
        capabilities.log_capabilities()

    assert caplog.records[-1].levelno == logging.WARNING


def test_healthy_capability_logs_info(monkeypatch, caplog) -> None:
    _patch_installed(monkeypatch, True)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "pdf_parser", "pypdf")

    with caplog.at_level(logging.INFO, logger="kb.common.capabilities"):
        capabilities.log_capabilities()

    assert caplog.records[-1].levelno == logging.INFO

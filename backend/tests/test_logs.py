import logging
import sys
from io import StringIO

from kb.common import logs
from kb.common.config import settings
from kb.common.pii import redact_text, redact_value


def test_redact_text_replaces_common_pii():
    text = "电话 13800138000，邮箱 user@example.com，身份证 110101199001011234，IP 10.0.0.1"

    redacted = redact_text(text)

    assert "13800138000" not in redacted
    assert "user@example.com" not in redacted
    assert "110101199001011234" not in redacted
    assert "10.0.0.1" not in redacted
    assert "[手机号]" in redacted


def test_redact_text_handles_country_code_and_landline():
    redacted = redact_text("手机 +86 138-0013-8000，座机 010-12345678")

    assert "138-0013-8000" not in redacted
    assert "010-12345678" not in redacted
    assert "[手机号]" in redacted
    assert "[电话]" in redacted


def test_redact_text_replaces_passport():
    redacted = redact_text("护照 E12345678，旧版 P1234567")

    assert "E12345678" not in redacted
    assert "P1234567" not in redacted
    assert redacted.count("[护照]") == 2


def test_redact_text_replaces_configured_terms(monkeypatch):
    monkeypatch.setattr(settings, "pii_extra_terms", "王风鸣,内部项目")

    redacted = redact_text("王风鸣负责内部项目")

    assert "王风鸣" not in redacted
    assert "内部项目" not in redacted
    assert redacted == "[敏感词]负责[敏感词]"


def test_extra_terms_ignore_pure_digits(monkeypatch):
    monkeypatch.setattr(settings, "pii_extra_terms", "86")

    redacted = redact_text("+86 13800138000")

    assert "13800138000" not in redacted
    assert "[手机号]" in redacted


def test_redact_value_recurses_into_dict_and_list():
    value = {"phone": "13800138000", "items": ["a@b.com", 800]}

    redacted = redact_value(value)

    assert redacted == {"phone": "[手机号]", "items": ["[邮箱]", 800]}


def test_pii_formatter_redacts_message_and_exception():
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logs._PIIFormatter("%(message)s"))
    logger = logging.getLogger("kb.test.logs.pii")
    old_handlers, old_propagate, old_level = logger.handlers[:], logger.propagate, logger.level
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        logger.info("电话 %s，邮箱 %s", "13800138000", "user@example.com")
        try:
            raise ValueError("身份证 110101199001011234")
        except ValueError:
            logger.exception("处理失败")
    finally:
        logger.handlers = old_handlers
        logger.propagate = old_propagate
        logger.setLevel(old_level)

    output = stream.getvalue()
    assert "13800138000" not in output
    assert "user@example.com" not in output
    assert "110101199001011234" not in output
    assert "[手机号]" in output
    assert "[邮箱]" in output
    assert "[身份证]" in output


def test_pii_formatter_reuses_handler_format():
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("kb %(message)s"))

    formatter = logs._pii_formatter(handler)

    assert isinstance(formatter, logs._PIIFormatter)
    assert formatter._fmt == "kb %(message)s"


def test_pii_filter_redacts_args_and_exception_text():
    record = logging.LogRecord(
        "kb.test", logging.INFO, __file__, 1, "电话 %s", ("13800138000",), None
    )

    assert logs._PIIFilter().filter(record) is True
    assert "[手机号]" in record.getMessage()

    try:
        raise ValueError("身份证 110101199001011234")
    except ValueError:
        failed = logging.LogRecord(
            "kb.test", logging.ERROR, __file__, 1, "失败", (), sys.exc_info()
        )
    logs._PIIFilter().filter(failed)

    assert failed.exc_text is not None
    assert "110101199001011234" not in failed.exc_text
    assert "[身份证]" in failed.exc_text

    try:
        raise ValueError("preset")
    except ValueError:
        preset = logging.LogRecord(
            "kb.test", logging.ERROR, __file__, 1, "失败", (), sys.exc_info()
        )
    preset.exc_text = "手机 13800138000"
    logs._PIIFilter().filter(preset)
    assert "13800138000" not in preset.exc_text
    assert "[手机号]" in preset.exc_text


def test_setup_logging_installs_one_filter_per_handler():
    logger = logging.getLogger("arq.worker")
    old_handlers = logger.handlers[:]
    handler = logging.StreamHandler(StringIO())
    logger.handlers = [handler]
    try:
        logs.setup_logging()
        logs.setup_logging()
        filters = [item for item in handler.filters if isinstance(item, logs._PIIFilter)]
        assert len(filters) == 1
    finally:
        logger.handlers = old_handlers

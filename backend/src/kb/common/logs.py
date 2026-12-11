"""进程启动时的日志装配。

uvicorn 只配置 uvicorn.*、arq 只配置 arq：两边都不碰 root，应用侧的 log.info
（能力探测、关键路径耗时）默认被 WARNING 吞掉，所以这里统一接管一次。
PII 脱敏同时装到 root 与这些库的 handler 上，避免库日志绕过应用侧 formatter。
"""

import logging
from typing import Any

from kb.common.pii import redact_text, redact_value

# httpx 每个出站请求都打 INFO，接管 root 后会把 ES / 模型调用刷满屏
_NOISY = ("httpx", "httpcore")
# 这些 logger 可能自带 handler；加 filter 才能让它们的日志也走 PII 脱敏。
_LOG_HANDLER_LOGGERS = (
    "",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "arq",
    "arq.worker",
    "arq.connections",
    "arq.jobs",
)
_DEFAULT_FORMAT = "%(levelname)s:%(name)s:%(message)s"


class _PIIFormatter(logging.Formatter):
    """先按原格式拼出完整日志（含异常栈），再统一脱敏。"""

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


class _PIIFilter(logging.Filter):
    """在 handler 格式化前替换 msg/args 与异常文本，保留 handler 原有格式。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if record.args is not None:
            record.args = _redact_args(record.args)
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            # 前面的 handler 可能已经格式化过异常栈；再次脱敏保证它不带 PII
            record.exc_text = redact_text(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_text(record.stack_info)
        return True


def _redact_args(args: Any) -> Any:
    """保留 tuple/dict 形状；logging 的 % 格式化不接受被改写成 list 的参数。"""
    if isinstance(args, tuple):
        return tuple(redact_value(item) for item in args)
    if isinstance(args, dict):
        return {key: redact_value(value) for key, value in args.items()}
    return redact_value(args)


def _pii_formatter(handler: logging.Handler) -> _PIIFormatter:
    """沿用 handler 原有格式；读不到就用默认格式，避免改变日志可读性。"""
    existing = handler.formatter
    fmt = getattr(existing, "_fmt", None) or _DEFAULT_FORMAT
    try:
        return _PIIFormatter(fmt, getattr(existing, "datefmt", None))
    except ValueError:
        return _PIIFormatter(_DEFAULT_FORMAT)


def _install_filter(handler: logging.Handler) -> None:
    if not any(isinstance(item, _PIIFilter) for item in handler.filters):
        handler.addFilter(_PIIFilter())


def setup_logging() -> None:
    """幂等：root 已有 handler 时 basicConfig 不做改动，重复调用安全。"""
    logging.basicConfig(level=logging.INFO)
    # root 的 formatter 兜底覆盖格式化后的内容；其他 handler 用 filter 保留原格式
    for handler in logging.getLogger().handlers:
        handler.setFormatter(_pii_formatter(handler))
    seen: set[int] = set()
    for name in _LOG_HANDLER_LOGGERS:
        for handler in logging.getLogger(name).handlers:
            if id(handler) in seen:
                continue
            seen.add(id(handler))
            _install_filter(handler)
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)

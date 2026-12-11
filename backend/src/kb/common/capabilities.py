"""可选依赖能力探测：把「extra 装没装」变成启动日志里的一行。

懒加载的代价是缺依赖只在第一次真正用到时才暴露（上传扫描件时才 warning）；
启动时探测一次，部署当天就能看到降级，而不是等用户踩到。
"""

from __future__ import annotations

import importlib.util
import logging
from dataclasses import dataclass

from kb.common.config import settings

log = logging.getLogger(__name__)

# 与 pyproject 的 ocr / heavy extra 对齐；改依赖清单时同步这里
OCR_MODULES = ("rapidocr", "pypdfium2")
DOCLING_MODULES = ("docling",)


@dataclass(frozen=True)
class Capability:
    """一个可选能力的探测结果；status 是给日志看的短文案。"""

    name: str
    status: str
    is_degraded: bool


def is_installed(module: str) -> bool:
    """模块能否导入。只查 spec 不真 import：引擎构造会加载 onnx 模型，启动日志不该付这个代价。"""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        # 父包不存在时 find_spec 抛异常，不是返回 None
        return False


def inspect() -> list[Capability]:
    """当前配置下会用到的可选能力；没选 docling 时不检查 heavy。"""
    return [_ocr_capability(), _parser_capability()]


def log_capabilities() -> None:
    """启动时打一行能力清单；缺 extra 用 warning，免得被默认日志级别过滤掉。"""
    caps = inspect()
    line = "；".join(f"{cap.name} {cap.status}" for cap in caps)
    if any(cap.is_degraded for cap in caps):
        log.warning("可选依赖：%s。补装见 README 的「待补的外部配置」", line)
    else:
        log.info("可选依赖：%s", line)


def _missing(modules: tuple[str, ...]) -> list[str]:
    return [name for name in modules if not is_installed(name)]


def _ocr_capability() -> Capability:
    if not settings.ocr_enabled:
        return Capability("OCR", "关闭（OCR_ENABLED=false）", False)
    missing = _missing(OCR_MODULES)
    if missing:
        names = "、".join(missing)
        return Capability("OCR", f"不可用（缺 {names}，扫描件按无文字处理）", True)
    return Capability("OCR", "已安装", False)


def _parser_capability() -> Capability:
    parser = settings.pdf_parser
    if parser == "docling":
        if _missing(DOCLING_MODULES):
            return Capability("PDF 解析", "docling 不可用（缺 heavy extra，PDF 会解析失败）", True)
        return Capability("PDF 解析", "docling 已安装", False)
    if parser == "pypdf":
        return Capability("PDF 解析", "pypdf", False)
    # 拼错的值会被 parsing.py 静默按 pypdf 处理，必须让人看见
    return Capability("PDF 解析", f"未知取值 {parser!r}，实际按 pypdf 处理", True)

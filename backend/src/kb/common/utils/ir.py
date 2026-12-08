"""解析产物的中间表示（IR）：下游只认 Block 列表，不关心原始格式。"""

from __future__ import annotations

from dataclasses import dataclass, field


class ParseError(Exception):
    """解析失败，消息直接展示给用户。"""


@dataclass
class Block:
    kind: str  # text | heading | table | list
    text: str
    page: int | None = None
    level: int = 0
    ocr: bool = False


@dataclass
class ParsedDoc:
    blocks: list[Block] = field(default_factory=list)
    page_count: int | None = None
    ocr_pages: int = 0

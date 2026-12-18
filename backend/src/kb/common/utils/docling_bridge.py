"""向 JVM 入库进程提供同一套 Docling 文档块。"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from kb.common.utils.parsing import ParseError, parse_document


def main() -> None:
    """将解析结果写到调用方指定的 UTF-8 JSON 文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        payload = asdict(parse_document(args.input, "document.pdf"))
    except ParseError as exc:
        payload = {"error": str(exc).replace(str(args.input), "PDF 文件")}
    args.output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()

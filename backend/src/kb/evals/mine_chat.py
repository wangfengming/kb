"""从真实对话里挖评测候选：问题 + 路由 + 来源文档。

只读 messages，不调用模型；输出到 var/eval/mined.jsonl，默认不进 git。
用法：
    cd backend && uv run python -m kb.evals.mine_chat
    cd backend && uv run python -m kb.evals.mine_chat --limit 30
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path
from typing import Any

import asyncpg

from kb.common.config import settings

GREETING = re.compile(
    r"^\s*(你好|您好|hi|hello|hi there|嗨|在吗|谢谢|多谢|感谢|早上好|晚上好|再见)"
    r"[\s!！。.~～?？]*$",
    re.I,
)
SPACES = re.compile(r"\s+")
META = re.compile(
    r"^(你可以做什么|你能做什么|现在呢|然后呢|继续|还有呢|第二个问题)[\s!！。.~～?？]*$", re.I
)
ROUTES = ("kb", "web")


def _dsn() -> str:
    """settings 用 SQLAlchemy 前缀；裸 asyncpg 只认 postgresql://。"""
    return settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _sources(value: Any) -> list[dict]:
    """asyncpg 的 jsonb 可能给 str，也可能给 list；两种都接受。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _doc_names(sources: list[dict]) -> list[str]:
    """按出现顺序去重文档名；web 来源不参与 expect_docs。"""
    names: list[str] = []
    for item in sources:
        if item.get("source_type") != "document":
            continue
        name = item.get("doc_name")
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def _clean(question: str) -> str:
    return SPACES.sub(" ", question).strip()


def _skip(question: str) -> bool:
    """寒暄、元问题和超长问题不进评测：它们测不出检索。"""
    return bool(GREETING.match(question) or META.match(question)) or not (2 <= len(question) <= 500)


async def _fetch_rows() -> list[asyncpg.Record]:
    sql = """
    SELECT a.id, a.conversation_id, u.content AS question, a.route, a.sources
    FROM messages a
    JOIN LATERAL (
      SELECT content FROM messages u
      WHERE u.conversation_id = a.conversation_id
        AND u.role = 'user' AND u.id < a.id
      ORDER BY u.id DESC LIMIT 1
    ) u ON true
    WHERE a.role = 'assistant'
      AND a.route = ANY($1::text[])
      AND a.sources IS NOT NULL
      AND jsonb_array_length(a.sources) > 0
    ORDER BY a.id
    """
    conn = await asyncpg.connect(_dsn(), timeout=5)
    try:
        return await conn.fetch(sql, list(ROUTES))
    finally:
        await conn.close()


async def main() -> None:
    args = _parse_args()
    cases = await _collect(args.limit)
    out = Path(args.out)
    await asyncio.to_thread(_write_cases, out, cases)
    print(f"写入 {len(cases)} 题到 {out}")
    print("下一步：补 must_include / must_not_include，再跑评测确认基线与失败题。")


async def _collect(limit: int) -> list[dict]:
    rows = await _fetch_rows()
    cases: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        question = _clean(str(row["question"] or ""))
        if _skip(question) or question.casefold() in seen:
            continue
        seen.add(question.casefold())
        cases.append(
            {
                "question": question,
                "route": row["route"],
                "expect_docs": _doc_names(_sources(row["sources"])),
            }
        )
        if limit and len(cases) >= limit:
            break
    return cases


def _write_cases(path: Path, cases: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n",
        encoding="utf-8",
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="从真实对话里挖评测候选")
    parser.add_argument("--out", default="var/eval/mined.jsonl", help="输出 JSONL 路径")
    parser.add_argument("--limit", type=int, default=0, help="最多输出 N 题，0 表示全部")
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit 不能为负")
    return args


if __name__ == "__main__":
    asyncio.run(main())

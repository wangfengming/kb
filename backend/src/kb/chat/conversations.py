"""会话管理：列表检索、改名、删除与历史消息分页。"""

from __future__ import annotations

import asyncio
import logging
import re

from sqlalchemy.engine import Row

from kb.chat import conversation_index, conversations_db, db

log = logging.getLogger(__name__)

# 标题直接进侧栏，首条提问里的 markdown 源码不能原样留着。只覆盖常见语法：
# 目标是与正文渲染出来的样子一致，不追求完整解析。
_FENCE_LINE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})")
_RULE_LINE = re.compile(r"^[ \t]{0,3}(?:[-*_][ \t]*){3,}$")
_BLOCK_PREFIX = re.compile(r"^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|(?:[-+*]|\d{1,9}[.)])[ \t]+)")
# 表头分隔行（|---|:--:|）是纯排版，整行丢掉；要求带竖线，避免把普通分隔线当表格
_TABLE_SEPARATOR = re.compile(
    r"^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*$"
)
_IMAGE = re.compile(r"!\[([^\]\n]*)\]\([^)\n]*\)")
_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
# 与 CommonMark 一致：* 可以在词中间成对（中文*重点*内容），_ 不行（snake_case 要原样留下）
_ITALIC_STAR = re.compile(r"\*(?=\S)(.+?)(?<=\S)\*")
_ITALIC_UNDER = re.compile(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_")
_CODE = re.compile(r"`+([^`\n]*)`+")
_HTML_TAG = re.compile(r"</?[A-Za-z][^>\n]*>")


def _table_cells(line: str) -> str:
    """表格行 → 单元格文字；竖线是排版符号，不进标题。"""
    cells = (cell.strip() for cell in line.strip(" \t|").split("|"))
    return " ".join(cell for cell in cells if cell)


def derive_title(message: str) -> str:
    """首条提问 → 会话标题：去掉 markdown 标记并折叠空白，截断由 db 层负责。

    代码围栏只去掉围栏行，代码内容保留；整条消息都是标记时返回空串，由调用方兜底。
    """
    lines: list[str] = []
    for line in message.splitlines():
        if _FENCE_LINE.match(line) or _RULE_LINE.match(line) or _TABLE_SEPARATOR.match(line):
            continue
        if line.lstrip().startswith("|"):
            lines.append(_table_cells(line))
        else:
            lines.append(_BLOCK_PREFIX.sub("", line))
    text = " ".join(lines)
    text = _IMAGE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _BOLD.sub(r"\2", text)
    text = _STRIKE.sub(r"\1", text)
    text = _ITALIC_STAR.sub(r"\1", text)
    text = _ITALIC_UNDER.sub(r"\1", text)
    text = _CODE.sub(r"\1", text)
    text = _HTML_TAG.sub(" ", text)
    return " ".join(text.split())


async def list_conversations(limit: int, keyword: str) -> list[dict]:
    """最近会话列表；keyword 只匹配标题，走 ES，不可用时降级为标题 LIKE。"""
    keyword = keyword.strip()
    if not keyword:
        rows = await conversations_db.list_recent(limit)
    else:
        ids = await _search_title_ids(keyword, limit)
        if ids is None:
            rows = await conversations_db.list_by_title_like(keyword, limit)
        else:
            rows = await _rows_in_es_order(ids)
    return [_row_payload(row) for row in rows]


async def _search_title_ids(keyword: str, limit: int) -> list[str] | None:
    """标题命中的会话 id，保持 ES 的相关性顺序；ES 不可用时返回 None 表示降级。"""
    try:
        return await conversation_index.search_titles(keyword, limit)
    except Exception as exc:  # noqa: BLE001 - 搜索是增强项，失败要降级而不是让列表报错
        log.warning("ES 标题检索不可用，降级为标题 LIKE：%s", exc)
        return None


async def _rows_in_es_order(ids: list[str]) -> list[Row]:
    """按 id 回表并还原 ES 顺序；ES 里残留的已删会话在这里被丢掉。"""
    rows = await conversations_db.list_by_ids(ids)
    by_id = {row.id: row for row in rows}
    return [by_id[conv_id] for conv_id in ids if conv_id in by_id]


async def ensure_conversation(conv_id: str | None, first_message: str) -> tuple[str, str | None]:
    """取或建会话，返回 (会话 id, 新建时的标题)。

    标题由首条提问派生；已存在的会话返回 None —— 后来的提问不改标题。
    新建时把标题索引丢到后台，不占首 token 时延。
    """
    title = derive_title(first_message) or "未命名会话"
    new_id, stored_title = await conversations_db.ensure_conversation(conv_id, title)
    if stored_title is not None:
        _index_title_in_background(new_id, stored_title)
    return new_id, stored_title


# 标题索引后台任务：不留引用的话，任务对象可能被 GC 提前回收
_title_tasks: set[asyncio.Task[None]] = set()


def _index_title_in_background(conv_id: str, title: str) -> None:
    """ES 慢或挂掉时不能拖住 session 事件；失败由 _write_title 记日志。"""
    task = asyncio.create_task(_write_title(conv_id, title, create_only=True))
    _title_tasks.add(task)
    task.add_done_callback(_title_tasks.discard)


async def rename_conversation(conv_id: str, title: str) -> bool:
    """改会话标题；会话不存在返回 False。"""
    title = title.strip()
    renamed = await conversations_db.rename_conversation(conv_id, title)
    if renamed:
        # 与落库口径一致：db 里截到 80 个字符
        await _write_title(conv_id, title[:80])
    return renamed


async def delete_conversation(conv_id: str) -> bool:
    """删除会话及其全部消息；会话不存在返回 False。"""
    deleted = await conversations_db.delete_conversation(conv_id)
    if deleted:
        await _remove_title(conv_id)
    return deleted


async def _write_title(conv_id: str, title: str, *, create_only: bool = False) -> None:
    """写标题索引；ES 是派生数据，写失败只影响搜索，不影响会话本身。"""
    try:
        await conversation_index.index_title(conv_id, title, create_only=create_only)
    except Exception as exc:  # noqa: BLE001 - 标题索引失败不能挡住建会话与改名
        log.warning("会话标题写入 ES 失败（%s）：%s", conv_id, exc)


async def _remove_title(conv_id: str) -> None:
    """清标题索引；残留条目会让下次启动按数量对账时全量重建。"""
    try:
        await conversation_index.remove_title(conv_id)
    except Exception as exc:  # noqa: BLE001 - 会话已经删掉，索引失败不该回滚删除
        log.warning("会话标题从 ES 删除失败（%s）：%s", conv_id, exc)


async def list_messages(conv_id: str, limit: int, before: int | None) -> dict:
    """历史消息分页；before 传当前最早一条 id 向上翻页。"""
    rows = await db.list_messages_before(conv_id, before, limit)
    ordered = list(reversed(rows))
    return {
        "messages": [_message_payload(row) for row in ordered],
        "has_more": len(rows) == limit,
    }


def _message_payload(row: Row) -> dict:
    """单条消息的响应字段。"""
    return {
        "id": row.id,
        "role": row.role,
        "content": row.content,
        "route": row.route,
        "sources": row.sources,
        "trace": row.trace,
        "latency_ms": row.latency_ms,
        "created_at": row.created_at.isoformat(),
        "stopped": bool(row.stopped),
    }


def _row_payload(row: Row) -> dict:
    """单条会话的响应字段。"""
    return {
        "id": row.id,
        "title": row.title or "未命名会话",
        "message_count": row.message_count,
        "last_active_at": row.last_active_at.isoformat(),
    }

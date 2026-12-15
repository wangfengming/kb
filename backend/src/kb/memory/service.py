"""长期记忆：召回注入、轮次抽取、人工维护。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.engine import Row

from kb import providers
from kb.common import observability
from kb.common.config import settings
from kb.common.errors import Rejected
from kb.memory import db, extract, guard
from kb.memory.utils import (
    KIND_LABELS,
    MemoryDraft,
    normalize_content,
    parse_drafts,
    render_existing,
)

log = logging.getLogger(__name__)
LIST_LIMIT = 500
# 画像类记忆常驻，不受向量召回条数限制；身份通常只有姓名/工号/角色几条
IDENTITY_LIMIT = 10
# 向量不可用期间写入的记忆没有 embedding，向量召回带不上，按最近使用兜底几条
UNEMBEDDED_LIMIT = 3


@dataclass
class Memory:
    """注入提示词与轨迹展示需要的字段。"""

    id: str
    kind: str
    content: str


async def list_all() -> list[Row]:
    """全部记忆，供管理页展示。"""
    return await db.list_all(LIST_LIMIT)


async def all_map() -> dict[str, Memory]:
    """当前全部记忆的 id → 内容映射，用于会话级记忆增量比对。"""
    return {row.id: _memory(row) for row in await db.list_all(LIST_LIMIT)}


async def by_ids(memory_ids: list[str]) -> list[Memory]:
    """按 id 取记忆当前值；会话只存 id，值每轮现读，避免快照过期。"""
    return [_memory(row) for row in await db.list_by_ids(memory_ids)]


@observability.observed("memory.recall", capture_input=False)
async def recall_with_vector(vector: list[float] | None) -> list[Memory]:
    """用已算好的 query 向量召回记忆；画像身份始终带上，失败由调用方降级。"""
    if not settings.memory_enabled:
        return []
    rows = await db.recall(vector, settings.memory_top_k)
    identities = await db.list_by_kind("profile", IDENTITY_LIMIT)
    unembedded = await db.list_unembedded(UNEMBEDDED_LIMIT) if vector is not None else []
    merged = _merge(identities, rows, unembedded)
    # 记账失败只影响淘汰顺序，不能把已经召回的上下文丢掉
    try:
        await db.touch([row.id for row in merged])
    except Exception as exc:  # noqa: BLE001
        log.warning("记忆使用次数更新失败：%s", exc)
    return [_memory(row) for row in merged]


@observability.observed("memory.remember", capture_input=False)
async def remember_turn(
    question: str,
    conversation_id: str,
    context: str = "",
    usage_out: dict | None = None,
) -> tuple[int, int, dict]:
    """从用户这句话抽取记忆，返回（新增条数，更新条数，模型用量）。

    传入 usage_out 时在抽取成功后立即写入：后续写库失败，调用方仍能记这笔模型用量。
    与已有记忆重复或冲突时按模型给出的 replace_id 原地更新。
    模型或向量服务失败抛 ProviderError / 其它异常，由对话层降级，不影响回答。
    """
    if not settings.memory_enabled:
        return 0, 0, {}
    candidates = await _similar(question)
    payload, usage = await extract.extract_drafts(
        question[:1500], context[:900] or "（无）", render_existing(candidates)
    )
    if usage_out is not None:
        usage_out.update(usage)
    drafts = parse_drafts(payload, {item.id for item in candidates})
    if not drafts:
        return 0, 0, usage
    drafts = await guard.filter_drafts(drafts)
    if not drafts:
        return 0, 0, usage
    added, updated = await _write_drafts(drafts, conversation_id)
    return added, updated, usage


async def _write_drafts(drafts: list[MemoryDraft], conversation_id: str) -> tuple[int, int]:
    """写入通过守卫的记忆；返回（新增，更新）。"""

    vectors = await _embed_many([draft.content for draft in drafts])
    added = updated = 0
    for draft, vector in zip(drafts, vectors, strict=True):
        if draft.replace_id:
            await db.update(
                memory_id=draft.replace_id,
                content=draft.content,
                vector=vector,
                is_pinned=None,
                kind=draft.kind,
                origin="extracted",
            )
            updated += 1
            continue
        await db.insert(
            kind=draft.kind,
            content=draft.content,
            vector=vector,
            origin="extracted",
            source_conversation_id=conversation_id,
        )
        added += 1
    await db.prune(settings.memory_max_items)
    return added, updated


async def create(content: str, kind: str, is_pinned: bool) -> Row:
    """人工新增一条记忆。"""
    text = _require_content(content)
    _require_kind(kind)
    vector = await _embed_or_reject(text)
    row = await db.insert(
        kind=kind, content=text, vector=vector, origin="manual", is_pinned=is_pinned
    )
    await db.prune(settings.memory_max_items)
    return row


async def update(
    memory_id: str,
    content: str | None,
    is_pinned: bool | None,
    kind: str | None,
) -> Row | None:
    """改正文 / 置顶 / 类型；正文变了就同步重算向量。"""
    text = _require_content(content) if content is not None else None
    if kind is not None:
        _require_kind(kind)
    vector = await _embed_or_reject(text) if text is not None else None
    return await db.update(
        memory_id=memory_id,
        content=text,
        vector=vector,
        is_pinned=is_pinned,
        kind=kind,
        # 正文被用户改写后，来源随之变为人工；只改置顶/类型时不带
        origin="manual" if text is not None else None,
    )


async def delete(memory_id: str) -> bool:
    """删除一条记忆。"""
    return await db.delete(memory_id)


async def _similar(question: str) -> list[Memory]:
    """抽取前先取相近的已有记忆，让模型判断重复与冲突。"""
    vector = await _embed(question, "query")
    if vector is None:
        return []
    rows = await db.similar(vector, settings.memory_top_k)
    return [_memory(row) for row in rows]


async def _embed(text: str, text_type: str) -> list[float] | None:
    """向量失败不阻断对话：记忆仍可写入，只是召回退回按时间排序。"""
    try:
        if text_type == "query":
            return await providers.embed_query(text)
        return (await providers.embed([text], text_type))[0]
    except providers.ProviderError as exc:
        log.warning("记忆向量不可用：%s", exc)
        return None


async def _embed_many(texts: list[str]) -> list[list[float] | None]:
    try:
        return list(await providers.embed(texts, "document"))
    except providers.ProviderError as exc:
        log.warning("记忆向量不可用：%s", exc)
        return [None] * len(texts)


async def _embed_or_reject(text: str) -> list[float]:
    """人工写入时要求向量可用，否则这条记忆永远只能靠时间排序召回。"""
    vector = await _embed(text, "document")
    if vector is None:
        raise Rejected("向量服务不可用，暂时无法保存记忆", 503)
    return vector


def _require_content(raw: str | None) -> str:
    text = normalize_content(raw or "")
    if text is None:
        raise Rejected("记忆内容需在 4-120 字之间，且不能是问句")
    return text


def _require_kind(kind: str) -> None:
    if kind not in KIND_LABELS:
        raise Rejected("未知的记忆类型")


def _memory(row: Row) -> Memory:
    return Memory(row.id, row.kind, row.content)


def _merge(*groups: list[Row]) -> list[Row]:
    """按 id 去重合并，前面的组优先：身份 → 向量召回 → 无向量兜底。"""
    seen: set[str] = set()
    merged: list[Row] = []
    for group in groups:
        for row in group:
            if row.id in seen:
                continue
            seen.add(row.id)
            merged.append(row)
    return merged

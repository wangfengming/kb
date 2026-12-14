"""db 层迁移集成验证：连真实 PG 走各模块主链路，不属于 pytest 套件。"""

import asyncio
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from kb.chat.db import conversations as conv_db
from kb.chat.db import messages as chat_db
from kb.common.db import begin_conn, close_engine, get_engine
from kb.common.utils.chunking import Chunk
from kb.documents import db as doc_db
from kb.memory import db as memory_db
from kb.memory.models import Memory
from kb.retrieval import retrieval


def _vec(seed: float) -> list[float]:
    return [round(seed, 6)] * 1024


async def main() -> None:
    # --- chat ---
    conv_id, created = await conv_db.ensure_conversation(None)
    assert created and conv_id
    # 已存在的会话不算新建：后来的消息不能再触发起名与索引
    assert await conv_db.ensure_conversation(conv_id) == (conv_id, False)
    msg_id = await chat_db.add_user_message(conv_id, "你好", None)
    assert msg_id > 0
    await chat_db.add_assistant_message(
        conv_id,
        "回答",
        "kb",
        {
            "confidence": 0.9,
            "reason": "命中",
            "probe_top1": 0.8,
            "sources": [{"doc_name": "x", "snippet": "y"}],
            "trace": [{"step": "search"}],
            "latency_ms": {"total": 12},
        },
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_cache_hit_tokens": 3,
            "prompt_cache_miss_tokens": 7,
        },
    )
    history = await chat_db.load_history(conv_id)
    assert [m["role"] for m in history] == ["user", "assistant"]
    usage = await chat_db.load_usage(conv_id)
    assert usage["input_tokens"] == 10 and usage["cache_hit_tokens"] == 3

    # 新会话没有标题：先改名，再验证 LIKE 的通配符转义
    assert await conv_db.rename_conversation(conv_id, "smoke 会话")
    assert await conv_db.list_by_title_like("100%_", 20) == []
    rows = await conv_db.list_by_title_like("smoke", 20)
    assert any(row.id == conv_id for row in rows), rows
    assert rows[0].message_count >= 2
    assert await conv_db.list_recent(20)
    assert await conv_db.list_by_ids([]) == []
    assert any(row.id == conv_id for row in await conv_db.list_by_ids([conv_id]))

    await conv_db.save_summary_state(conv_id, "摘要", msg_id)
    summary, upto, memory_ids = await conv_db.load_context_state(conv_id)
    assert summary == "摘要" and upto == msg_id and memory_ids == []
    # 会话只记记忆 id，值不落这里；合并是幂等的，重复并入不会重复
    assert await conv_db.add_memory_ids(conv_id, ["m1", "m2"], {"m1", "m2"}) == ["m1", "m2"]
    assert await conv_db.add_memory_ids(conv_id, ["m1"], {"m1", "m2"}) == ["m1", "m2"]
    # 记忆库里已经删掉的那条，下次合并时顺手清掉
    assert await conv_db.add_memory_ids(conv_id, [], {"m1"}) == ["m1"]
    _, _, memory_ids = await conv_db.load_context_state(conv_id)
    assert memory_ids == ["m1"]
    # text() 查出来的 jsonb 数组必须已经是 list：按字符串处理会静默算错
    _, usage_ids, _ = await chat_db.load_usage_context(conv_id)
    assert isinstance(usage_ids, list) and usage_ids == ["m1"]
    # 记忆不再落 messages：历史里只有对话
    assert [m["role"] for m in await chat_db.load_history(conv_id)] == ["user", "assistant"]
    assert await conv_db.rename_conversation(conv_id, "改名")
    assert await conv_db.delete_conversation(conv_id)

    # --- documents + chunks（版本事务与批插） ---
    doc_id = str(uuid.uuid4())
    row = await doc_db.insert_document(
        doc_id,
        "smoke.pdf",
        "application/pdf",
        100,
        f"key/{doc_id}",
        uuid.uuid4().hex,
        "text-embedding-v4",
        1024,
    )
    assert row.status == "pending"
    version = await doc_db.load_version(doc_id)
    indexed = await doc_db.replace_chunks(
        doc_id,
        version,
        [
            Chunk(ord=1, page=1, heading_path="一", text="第一段", parent_text=None, ocr=False),
            Chunk(ord=2, page=2, heading_path="二", text="第二段", parent_text=None, ocr=False),
        ],
        [_vec(0.1), _vec(0.9)],
        2,
        0,
        "# 正文",
    )
    assert indexed is not None and len(indexed) == 2
    assert (await doc_db.find_document(doc_id)).status == "ready"

    # --- retrieval（向量召回连真实 PG） ---
    engine = await get_engine()
    async with engine.connect() as conn:
        hits = await retrieval.vector_search(conn, _vec(0.9), None, 3)
    assert any(hit.doc_id == doc_id for hit in hits), hits

    # 限定文档范围：向量与回表都只返回该文档；空 doc_ids 直接返回空，不发查询
    async with engine.connect() as conn:
        scoped = await retrieval.vector_search(conn, _vec(0.9), [doc_id], 3)
    assert scoped and all(hit.doc_id == doc_id for hit in scoped), scoped
    async with engine.connect() as conn:
        assert await retrieval.vector_search(conn, _vec(0.9), [], 3) == []

    chunk_ids = [chunk_id for chunk_id, _ in indexed]
    async with engine.connect() as conn:
        hydrated = await retrieval.hydrate_hits(
            conn, [(chunk_id, 1.0) for chunk_id in chunk_ids], [doc_id]
        )
        assert len(hydrated) == len(chunk_ids), hydrated
        other = str(uuid.uuid4())
        assert await retrieval.hydrate_hits(conn, [(chunk_ids[0], 1.0)], [other]) == []

    bumped = await doc_db.bump_version(doc_id)
    assert bumped.status == "pending"
    assert await doc_db.load_version(doc_id) == version + 1
    stale = await doc_db.replace_chunks(
        doc_id,
        version,
        [Chunk(ord=3, page=None, heading_path="三", text="x", parent_text=None, ocr=False)],
        [_vec(0.5)],
        3,
        0,
        "# 新",
    )
    assert stale is None, "过期版本必须整体拒绝"

    # --- memory（向量写读） ---
    mem = await memory_db.insert(
        kind="preference", content="喜欢简洁", vector=_vec(0.5), origin="manual"
    )
    assert mem.kind == "preference"
    assert mem.origin == "manual"
    rows = await memory_db.list_by_ids([mem.id])
    assert len(rows) == 1 and rows[0].content == "喜欢简洁"
    assert await memory_db.list_by_ids([]) == []
    similar = await memory_db.similar(_vec(0.5), 5)
    assert any(row.id == mem.id for row in similar)
    # 两种召回路径都走同一份 RETURNING：uuid 列必须已经是 str
    recalled = await memory_db.recall(_vec(0.5), 1000)
    assert any(row.id == mem.id for row in recalled)
    assert all(isinstance(row.id, str) for row in recalled)
    assert any(row.id == mem.id for row in await memory_db.recall(None, 1000))
    # prune 删除分支：造一条 1970 年的临时记忆，保证它最旧；上限设为
    # “现有非置顶条数 - 1”，只会删掉它，不能碰真实数据
    oldest = await memory_db.insert(
        kind="context", content="最旧的临时记忆", vector=None, origin="manual"
    )
    async with begin_conn() as conn:
        await conn.execute(
            update(Memory)
            .where(Memory.id == oldest.id)
            .values(created_at=datetime(1970, 1, 1, tzinfo=UTC), last_used_at=None)
        )
        keep = await conn.scalar(
            select(func.count()).select_from(Memory).where(Memory.is_pinned.is_(False))
        )
    assert keep is not None
    assert await memory_db.prune(keep - 1) == 1
    assert await memory_db.list_by_ids([oldest.id]) == []
    assert len(await memory_db.list_by_ids([mem.id])) == 1
    updated = await memory_db.update(
        memory_id=mem.id,
        content="喜欢极简",
        vector=_vec(0.6),
        is_pinned=True,
        kind=None,
        origin="manual",
    )
    assert updated.content == "喜欢极简" and updated.is_pinned
    assert await memory_db.delete(mem.id)

    await doc_db.delete_document(doc_id)
    await close_engine()
    print("DB SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())

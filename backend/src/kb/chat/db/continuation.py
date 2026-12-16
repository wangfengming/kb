"""续写的库操作：读取可续写的半截回答、把增量追加回去。

常规消息读写留在 db.py；这里只处理「对已有 assistant 消息的追加」，
stopped 乐观锁也只属于这条路径。
"""

from __future__ import annotations

from sqlalchemy import func, select, update

from kb.chat.db import message_index
from kb.chat.db.messages import upsert_usage
from kb.chat.models import Message
from kb.common.db import begin_conn, get_conn


async def load_continuable_answer(conv_id: str, message_id: int) -> dict | None:
    """取可续写的半截回答及其提问；不是会话最后一条、已续写过都返回 None。"""
    async with get_conn() as conn:
        row = (
            await conn.execute(
                select(
                    Message.id,
                    Message.role,
                    Message.content,
                    Message.route,
                    Message.sources,
                    Message.trace,
                    Message.stopped,
                ).where(Message.id == message_id, Message.conversation_id == conv_id)
            )
        ).one_or_none()
        if row is None:
            return None
        last_id = await conn.scalar(
            select(func.max(Message.id)).where(Message.conversation_id == conv_id)
        )
        # 只允许续写最后一条：否则新内容会插进历史中间，和后一轮的提问错位
        if last_id != row.id or row.role != "assistant" or not row.stopped:
            return None
        if not (row.content or "").strip():
            return None
        question = (
            await conn.execute(
                select(Message.id, Message.content, Message.rewritten_query)
                .where(
                    Message.conversation_id == conv_id,
                    Message.role == "user",
                    Message.id < row.id,
                )
                .order_by(Message.id.desc())
                .limit(1)
            )
        ).one_or_none()
    if question is None:
        return None
    return {
        "message_id": int(row.id),
        "content": row.content or "",
        "route": row.route or "chat",
        "sources": list(row.sources or []),
        "trace": row.trace,
        "question_id": int(question.id),
        # 优先用补全后的独立问题：第一次生成就是拿它检索和作答的
        "question": str(question.rewritten_query or question.content or ""),
    }


async def append_answer(
    message_id: int,
    delta: str,
    *,
    usage: dict,
    elapsed_ms: int,
    trace: dict,
    finished: bool,
) -> bool:
    """把续写内容追加到半截回答。

    stopped 当乐观锁：同一轮只允许一次续写成功；取消时保留 stopped，用户还能再点继续。
    返回 False 表示这条已经不是可续写状态，本次内容没有落库。
    """
    async with begin_conn() as conn:
        row = (
            await conn.execute(
                select(
                    Message.conversation_id,
                    Message.content,
                    Message.usage,
                    Message.latency_ms,
                    Message.stopped,
                )
                .where(Message.id == message_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None or not row.stopped:
            return False
        # 原消息的 latency_ms 是阶段耗时字典；续写只追加总耗时，阶段值保持第一次生成时的口径
        latency = dict(row.latency_ms or {}) if isinstance(row.latency_ms, dict) else {}
        latency["total_ms"] = int(latency.get("total_ms") or 0) + elapsed_ms
        values: dict = {
            "content": (row.content or "") + delta,
            "usage": _sum_usage(row.usage or {}, usage),
            "latency_ms": latency,
            "trace": trace,
        }
        if finished:
            values["stopped"] = False
        await conn.execute(update(Message).where(Message.id == message_id).values(**values))
        await conn.execute(upsert_usage(str(row.conversation_id), usage))
        conv_id = str(row.conversation_id)
        content = values["content"]
    # 续写改的是同一条消息的正文：索引不跟着更新的话，搜到的还是半截回答
    await message_index.index_message(conv_id, message_id, "assistant", str(content))
    return True


def _sum_usage(existing: dict, delta: dict) -> dict:
    """两轮用量逐键相加；非数字字段（如模型名）以后来的为准。"""
    total = dict(existing)
    for key, value in delta.items():
        current = total.get(key)
        total[key] = (
            current + value if isinstance(current, int) and isinstance(value, int) else value
        )
    return total

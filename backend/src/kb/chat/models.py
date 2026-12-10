"""chat 领域表模型：会话、消息与用量。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from kb.common.models import Base


class Conversation(Base):
    """会话；含长期记忆快照、记忆补丁与滚动摘要水位。"""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    title: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    memory_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    memory_seen: Mapped[dict | None] = mapped_column(JSONB)
    # 记忆差量补丁 {memory_id: {kind, content, from?, deleted?}}；按 id 覆盖，不随轮次增长
    memory_updates: Mapped[dict | None] = mapped_column(JSONB)
    summary: Mapped[str | None]
    summary_upto: Mapped[int | None] = mapped_column(BigInteger)


class Message(Base):
    """会话消息；jsonb 列由 SQLAlchemy 自动编解码。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(UUID(as_uuid=False))
    role: Mapped[str]
    content: Mapped[str]
    route: Mapped[str | None]
    confidence: Mapped[float | None]
    route_reason: Mapped[str | None]
    probe_top1: Mapped[float | None]
    latency_ms: Mapped[dict | None] = mapped_column(JSONB)
    sources: Mapped[list | None] = mapped_column(JSONB)
    trace: Mapped[list | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    rewritten_query: Mapped[str | None]
    usage: Mapped[dict | None] = mapped_column(JSONB)
    # 用户主动停止时保留的半截回答；重新生成会整条替换
    stopped: Mapped[bool] = mapped_column(default=False)


class ConversationUsage(Base):
    """会话累计用量计数器；每轮 UPSERT 累加。"""

    __tablename__ = "conversation_usage"

    conversation_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cache_hit_tokens: Mapped[int]
    cache_miss_tokens: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())

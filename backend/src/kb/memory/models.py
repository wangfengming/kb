"""memory 领域表模型：长期记忆条目。"""

from __future__ import annotations

from datetime import datetime

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import DateTime, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from kb.common.models import Base


class Memory(Base):
    """长期记忆条目。"""

    __tablename__ = "memories"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, server_default=func.gen_random_uuid()
    )
    kind: Mapped[str]
    content: Mapped[str]
    origin: Mapped[str]
    embedding: Mapped[list[float] | None] = mapped_column(HALFVEC(1024))
    is_pinned: Mapped[bool]
    source_conversation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    use_count: Mapped[int]
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

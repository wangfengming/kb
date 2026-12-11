"""documents 领域表模型：文档与切片。"""

from __future__ import annotations

from datetime import datetime

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import BigInteger, DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from kb.common.models import Base


class Document(Base):
    """入库文档与解析状态机。"""

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    name: Mapped[str]
    mime: Mapped[str | None]
    size_bytes: Mapped[int]
    storage_key: Mapped[str]
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str]
    progress: Mapped[int]
    error: Mapped[str | None]
    page_count: Mapped[int | None]
    ocr_pages: Mapped[int]
    embedding_model: Mapped[str]
    embedding_dim: Mapped[int]
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    markdown: Mapped[str | None]


class Chunk(Base):
    """文档切片；embedding 用 pgvector halfvec。"""

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    doc_id: Mapped[str] = mapped_column(UUID(as_uuid=False))
    ord: Mapped[int]
    page: Mapped[int | None]
    heading_path: Mapped[str | None]
    text: Mapped[str]
    parent_text: Mapped[str | None]
    token_count: Mapped[int | None]
    ocr: Mapped[bool]
    embedding: Mapped[list[float] | None] = mapped_column(HALFVEC(1024))

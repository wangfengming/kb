"""记忆接口：列表、新增、修改、删除。"""

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.engine import Row

from kb.common.errors import NotFound
from kb.memory import service

router = APIRouter(prefix="/api/memories", tags=["memory"])


class MemoryIn(BaseModel):
    """新增记忆。"""

    content: str = Field(min_length=1, max_length=200)
    kind: Literal["profile", "preference", "context"] = "preference"
    is_pinned: bool = False


class MemoryPatch(BaseModel):
    """局部修改；只传要改的字段。"""

    content: str | None = Field(None, min_length=1, max_length=200)
    kind: Literal["profile", "preference", "context"] | None = None
    is_pinned: bool | None = None


def _payload(row: Row) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "content": row.content,
        "origin": row.origin,
        "is_pinned": row.is_pinned,
        "use_count": row.use_count,
        "source_conversation_id": row.source_conversation_id,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


@router.get("")
async def list_memories() -> list[dict]:
    """全部记忆，置顶与最近使用的在前。"""
    return [_payload(row) for row in await service.list_all()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_memory(body: MemoryIn) -> dict:
    """人工新增一条记忆。"""
    row = await service.create(body.content, body.kind, body.is_pinned)
    return _payload(row)


@router.patch("/{memory_id}")
async def update_memory(memory_id: str, body: MemoryPatch) -> dict:
    """改正文、类型或置顶状态。"""
    row = await service.update(memory_id, body.content, body.is_pinned, body.kind)
    if row is None:
        raise NotFound("记忆不存在")
    return _payload(row)


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(memory_id: str) -> Response:
    """删除一条记忆。"""
    if not await service.delete(memory_id):
        raise NotFound("记忆不存在")
    return Response(status_code=status.HTTP_204_NO_CONTENT)

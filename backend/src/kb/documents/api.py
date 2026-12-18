"""文档接口：只做参数校验、调 service、组装响应。"""

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Annotated

from arq.connections import ArqRedis
from fastapi import APIRouter, File, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from kb.common.config import settings
from kb.documents import service

router = APIRouter(prefix="/api/documents", tags=["documents"])

# 只内联浏览器能安全渲染的格式：HTML / SVG 这类可执行文档一旦 inline，
# 上传的文件就在本站同源下跑脚本。其余类型一律按下载返回。
_INLINE_MEDIA = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".txt": "text/plain",
    ".md": "text/plain",
    ".markdown": "text/plain",
    ".csv": "text/plain",
}


class DocumentOut(BaseModel):
    """文档列表项。"""

    id: str
    name: str
    mime: str | None
    size_bytes: int
    status: str
    progress: int
    error: str | None
    page_count: int | None
    ocr_pages: int
    embedding_model: str
    embedding_dim: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: service.DocumentView) -> "DocumentOut":
        """由 service 视图构造响应。"""
        return cls(**view.__dict__)


def _redis(request: Request) -> ArqRedis:
    return request.app.state.redis


async def _chunks(file: UploadFile) -> AsyncIterator[bytes]:
    while block := await file.read(settings.upload_chunk_bytes):
        yield block


def _declared_bytes(request: Request) -> int | None:
    value = request.headers.get("content-length")
    return int(value) if value and value.isdigit() else None


def _preview_media(path: Path, mime: str | None) -> tuple[str, str]:
    """返回 (media_type, content_disposition_type)；不可内联的类型走下载。"""
    inline_type = _INLINE_MEDIA.get(path.suffix.lower())
    if inline_type is not None:
        return inline_type, "inline"
    return mime or "application/octet-stream", "attachment"


@router.get("", response_model=list[DocumentOut])
async def list_documents() -> list[DocumentOut]:
    """列出最近文档。"""
    return [DocumentOut.from_view(view) for view in await service.list_documents()]


@router.get("/{doc_id}", response_model=DocumentOut)
async def get_document(doc_id: str) -> DocumentOut:
    """读取单个文档状态。"""
    return DocumentOut.from_view(await service.get_document(doc_id))


@router.get("/{doc_id}/file", response_class=FileResponse)
async def get_document_file(doc_id: str) -> FileResponse:
    """原文件：浏览器可安全预览的类型内联返回，其余走下载。"""
    original = await service.original_file(doc_id)
    media_type, disposition = _preview_media(original.path, original.mime)
    return FileResponse(
        original.path,
        media_type=media_type,
        filename=original.name,
        content_disposition_type=disposition,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def upload_document(request: Request, file: Annotated[UploadFile, File()]) -> dict:
    """流式接收文件，登记后异步解析。"""
    view, is_duplicate = await service.create_from_upload(
        _redis(request),
        _chunks(file),
        file.filename or "未命名",
        file.content_type,
        _declared_bytes(request),
    )
    return {
        "document": DocumentOut.from_view(view).model_dump(mode="json"),
        "duplicate": is_duplicate,
    }


@router.post("/{doc_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def reprocess_document(doc_id: str, request: Request) -> dict:
    """失败或需要重跑时重新入队。"""
    view = await service.reprocess_document(_redis(request), doc_id)
    return {"document": DocumentOut.from_view(view).model_dump(mode="json")}


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(doc_id: str) -> Response:
    """删除文档、切片与文件。"""
    await service.delete_document(doc_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{doc_id}/chunks")
async def list_chunks(
    doc_id: str,
    limit: Annotated[int, Query(ge=0)] = 20,
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
) -> list[dict]:
    """分页查看切片，用于调试与引用回溯。"""
    return await service.list_chunks(doc_id, limit, offset)


@router.get("/{doc_id}/content")
async def get_content(doc_id: str) -> dict:
    """文档正文（markdown）。chunks 是检索单元，会被切碎并去掉结构。"""
    return await service.get_content(doc_id)

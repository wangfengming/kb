"""对话接口：SSE、会话列表与历史消息。"""

import json
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, Query, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from kb.chat import conversations, service
from kb.chat import usage as usage_service
from kb.chat.edit import check_edit
from kb.chat.service import ChatRequest
from kb.chat.utils import ChatEvent
from kb.common.errors import NotFound

router = APIRouter(prefix="/api", tags=["chat"])


class ChatIn(BaseModel):
    """对话请求。"""

    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None
    doc_ids: list[str] | None = None
    web_mode: Literal["off", "auto", "force"] = "off"
    # 重新生成：沿用已有的用户消息，不再落库一条重复提问
    regenerate: bool = False
    # 编辑重发：改写最后一条提问，删掉它之后的消息；与 regenerate 互斥
    edit_message_id: int | None = None


class RenameIn(BaseModel):
    """会话改名。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=80)


def _sse(event: ChatEvent) -> str:
    data = json.dumps(event.payload, ensure_ascii=False)
    return f"event: {event.kind}\ndata: {data}\n\n"


async def _events(request: ChatRequest) -> AsyncIterator[str]:
    async for event in service.stream_reply(request):
        yield _sse(event)


@router.post("/chat")
async def chat(body: ChatIn) -> StreamingResponse:
    """SSE 流式回答。"""
    request = ChatRequest(
        message=body.message,
        conversation_id=body.conversation_id,
        doc_ids=body.doc_ids,
        web_mode=body.web_mode,
        regenerate=body.regenerate,
        edit_message_id=body.edit_message_id,
    )
    # 编辑的拒绝必须发生在响应头之前，否则只能以 SSE error 的形式出现
    await check_edit(request)
    return StreamingResponse(
        _events(request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/conversations")
async def list_conversations(
    limit: int = Query(50, ge=1, le=200),
    q: str = Query("", max_length=100),
) -> list[dict]:
    """最近的会话；q 只匹配标题。"""
    return await conversations.list_conversations(limit, q)


@router.patch("/conversations/{conv_id}")
async def rename_conversation(conv_id: str, body: RenameIn) -> dict:
    """改会话标题。"""
    if not await conversations.rename_conversation(conv_id, body.title):
        raise NotFound("会话不存在")
    return {"ok": True}


@router.delete("/conversations/{conv_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(conv_id: str) -> Response:
    """删除会话及其全部消息。"""
    if not await conversations.delete_conversation(conv_id):
        raise NotFound("会话不存在")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/conversations/{conv_id}/usage")
async def get_conversation_usage(conv_id: str) -> dict:
    """当前上下文水位与本会话累计 token；输入区环形图标用。"""
    snapshot = await usage_service.snapshot(conv_id)
    if snapshot is None:
        raise NotFound("会话不存在")
    return snapshot


@router.get("/conversations/{conv_id}/messages")
async def list_messages(
    conv_id: str,
    limit: int = Query(50, ge=1, le=200),
    before: int | None = Query(None, ge=1),
) -> dict:
    """历史消息；before 传当前最早一条的 id 即可向上翻页。"""
    return await conversations.list_messages(conv_id, limit, before)

"""编辑重发：只允许改最后一条提问，校验必须在开始流式响应之前完成。"""

from __future__ import annotations

from kb.chat.db import messages as db
from kb.chat.utils import ChatRequest
from kb.common.errors import Rejected


async def check_edit(request: ChatRequest) -> None:
    """校验编辑目标；拒绝要能在响应头之前抛成 4xx，不能混进 SSE 事件。"""
    message_id = request.edit_message_id
    if message_id is None:
        return
    if request.regenerate:
        raise Rejected("编辑提问不能同时要求重新生成")
    if not request.conversation_id:
        raise Rejected("编辑提问需要会话 id")
    if await db.last_user_message_id(request.conversation_id) != message_id:
        raise Rejected("只能编辑最后一条提问")

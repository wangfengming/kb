"""长期记忆抽取：LangChain + Pydantic 结构化输出。"""

from __future__ import annotations

from typing import Literal

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from kb.common.config import settings

# 静态规则单独成 system：抽取调用每次内容不同，但这段前缀能命中上下文缓存
SYSTEM_PROMPT = """你是长期记忆抽取器，只输出结构化结果，不要回答用户。

值得记：
- profile：稳定的身份、角色、职责、所在团队
- preference：对回答方式的偏好与要求（结论先行、表格、语言、长度、不要做什么）
- context：会持续一段时间的项目、目标、关注点

不要记：
- 一次性的问题本身、临时情绪
- 文档里的知识或事实（它们在知识库里，不在记忆里）
- 无法脱离本轮对话理解的片段

规则：
- content 用第三人称陈述用户，能独立理解，不超过 80 字；
- 已有记忆里已有同一条就不要重复输出；
- 措辞变化或前后冲突时，用 replace_id 指向已有记忆的 id 来更新；
- replace_id 只能取已有记忆里列出的 id，不能编造；
- 没有值得记的内容就返回空列表。"""

HUMAN_PROMPT = """已有记忆：
{existing}

对话上下文（只用于理解最新一句，不要从这里提取）：
{context}

最新一句（用户）：
{question}"""


class MemoryDraftItem(BaseModel):
    """一条待入库的记忆；业务规则仍由 parse_drafts 复核。"""

    kind: Literal["profile", "preference", "context"]
    content: str = Field(description="第三人称陈述用户，4-80 字，不能是问句")
    replace_id: str | None = Field(
        default=None, description="要覆盖的已有记忆 id；没有就返回 null"
    )


class ExtractedMemories(BaseModel):
    """一次抽取的结果；条数上限交给 parse_drafts，避免多一条就整轮失败。"""

    memories: list[MemoryDraftItem] = Field(default_factory=list)


PROMPT = ChatPromptTemplate.from_messages([("system", SYSTEM_PROMPT), ("human", HUMAN_PROMPT)])

# 复用同一个 runnable：它持有 httpx 连接池，每次新建等于每次抽取多一次握手
_chain: Runnable | None = None


def _chain_instance() -> Runnable:
    """懒加载并缓存抽取链；进程内复用同一个模型客户端。"""
    global _chain
    if _chain is None:
        llm = ChatOpenAI(
            model=settings.llm_classifier_model,
            api_key=settings.deepseek_api_key,
            base_url=settings.llm_base_url,
            temperature=0,
            # 同 intent：DeepSeek 只认 max_tokens，langchain 默认发的 max_completion_tokens 会被忽略
            extra_body={"max_tokens": settings.memory_extract_max_tokens},
            max_retries=2,
            request_timeout=30,
        )
        _chain = PROMPT | llm.with_structured_output(ExtractedMemories, method="json_schema")
    return _chain


async def extract_drafts(question: str, context: str, existing: str) -> dict:
    """抽取长期记忆，返回 parse_drafts 可消费的 payload；不可用时返回空。

    模型不可用、超时或结构化输出校验失败时抛出，由后台任务记录日志，不影响回答。
    """
    if settings.llm_provider == "stub" or not settings.deepseek_api_key:
        return {}
    result = await _chain_instance().ainvoke(
        {"question": question, "context": context, "existing": existing}
    )
    return result.model_dump() if isinstance(result, ExtractedMemories) else {}

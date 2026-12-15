"""会话标题：首问 → 「这个会话要做什么」的短标题，用低成本模型异步完成。

生成失败、超时或用户已经改名，都不覆盖库里已有的值——空标题由前端显示占位词。
"""

from __future__ import annotations

import logging

from kb.common import observability
from kb.common.config import settings
from kb.common.utils.messages import text_of
from kb.providers import llm

log = logging.getLogger(__name__)

# 模型输出是不可信文本：这里只把它压成一行标题，不做 markdown 解析
_LABELS = ("标题：", "标题:")
_MARKS = "#>*` \t"
_QUOTES = "\"'“”‘’「」『』"
# 即使要求不加标点，模型也常补一个句号
_TRAILING = "。．.！!？?；;，,、：:"

PROMPT = """给下面这句用户提问起一个会话标题，用来说明这个会话要做什么。
要求：
1. {max_chars} 个汉字以内，是短语，不是复述原句；
2. 保留人名、文档名、地名、代码名、域名等专有名词；
3. 只输出标题本身：不要引号、书名号、markdown、编号、结尾标点，也不要「标题：」前缀。
用户提问：
{message}"""


def clean_title(raw: str) -> str:
    """把模型输出收敛成一行标题：取首个非空行，去掉标签、引号与残留标记。"""
    line = next((item.strip() for item in raw.splitlines() if item.strip()), "")
    for label in _LABELS:
        line = line.removeprefix(label).strip()
    line = line.strip(_MARKS)
    line = line.strip(_QUOTES)
    # 先去掉结尾标点再去一次引号：模型常写成「标题」。
    line = line.rstrip(_QUOTES + _TRAILING).strip()
    return line[: settings.title_max_chars].strip()


async def generate_title(message: str) -> tuple[str | None, dict]:
    """首问 → 标题与本次模型用量；失败返回 (None, {})，侧栏继续显示占位词。"""
    if not message.strip():
        return None, {}
    if settings.llm_provider == "stub" or not settings.deepseek_api_key:
        return None, {}
    # 模型实例由 llm.chat_model 缓存，同一个配置复用连接池
    model = llm.chat_model(
        settings.title_model,
        temperature=0,
        max_tokens=64,
        timeout=settings.title_timeout_s,
        max_retries=0,
    )
    try:
        reply = await model.ainvoke(
            PROMPT.format(max_chars=settings.title_max_chars, message=message[:500]),
            config=observability.langchain_config(),
        )
    except Exception as exc:  # noqa: BLE001 - 标题是增强项，失败不能影响会话
        log.warning("会话标题生成失败：%s", exc)
        return None, {}
    usage = llm.token_usage(reply)
    title = clean_title(text_of(reply))
    return (title if len(title) >= 2 else None), usage

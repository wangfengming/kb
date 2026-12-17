"""意图分类与追问补全：LangChain + Pydantic 结构化输出。"""

from __future__ import annotations

import json
import logging
from functools import cache
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field

from kb.chat.utils import format_history
from kb.common import observability
from kb.common.config import settings
from kb.providers import llm

log = logging.getLogger(__name__)
HISTORY_CHARS = 600
# 摘要只用来让分类器知道早先聊过什么，太长会把 few-shot 的收益吃掉
SUMMARY_CHARS = 300
MAX_SUB_QUESTIONS = 3
MAX_SUB_QUESTION_CHARS = 120
# 子问题会被拼进 system 提示；不能让其中的标记提前闭合数据边界
PLAN_MARKERS = ("[会话检查点", "[用户记忆", "[/用户记忆")


class IntentResult(BaseModel):
    """一次意图判断的结构；只约束枚举与语义，文本长度由调用方截断。"""

    intent: Literal["chat", "kb", "web"]
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(description="一句话说明判型依据，不超过 50 字")
    is_question: bool
    multi_hop: bool = Field(
        description="回答是否需要多份资料：多实体、对比、流程多步；同一件事的追问为 false"
    )
    sub_questions: list[str] = Field(
        default_factory=list,
        description="multi_hop=true 时给出 2-3 个可独立检索的子问题；否则为空",
    )
    memory_candidate: bool = Field(
        description="当前消息是否表达了值得跨会话保留的用户身份、职责、偏好或长期背景"
    )
    standalone_question: str = Field(
        description="依赖上下文时补全后的独立问题；原句超过 200 字时返回空字符串"
    )


SYSTEM_PROMPT = """你是企业问答系统的意图分类器。只输出结构化结果，不要回答用户问题。

分类：
- chat：闲聊、寒暄、主观感受、改写、翻译、计算、稳定常识，不需要资料；
- kb：其余事实性问题，包括内部资料、私有记录、用户上传文档，也包括公开作品、人物、
  事件、法规、技术文档——用户可能已经把它们收进知识库；先查库，资料不足再联网；
- web：必须依赖实时或外部信息的问题：新闻、天气、公开行情/价格、赛事、最新版本，
  或用户明确要求联网搜索。

判断规则：
- 默认 kb：公开作品、人物、事件不等于必须联网，知识库里可能就有；先按 kb 处理；
- 问题里的“价格/标准/流程”如果指公司内部，仍判 kb；只有公开行情或实时价格才判 web；
- 只有明确需要实时信息、用户要求联网、或知识库明显覆盖不了的时效性内容才判 web；
- 不确定 -> kb；允许联网时，kb 分支在资料不足后仍可补查；
- 要求读取、通读、总结已上传的文档 / 文件 -> kb；
- 寒暄和纯粹主观感受 -> chat；
- 具体可核实事实即使出现在闲聊里，也不归 chat；
- is_question 表示这句话是否在询问信息或要求查询，而不是陈述/寒暄；
- multi_hop 表示回答是否需要多份资料（多实体、对比、流程多步）；
  只是换种说法追问同一件事时为 false；
- multi_hop=true 时，sub_questions 给出 2-3 个可独立检索的子问题，按依赖顺序排列；
  每个子问题只包含一个检索目标，不要写“然后/根据上文”，不要给出答案；
- multi_hop=false 时，sub_questions 返回空数组；不要为了凑数拆同一件事；
- memory_candidate 独立于问答意图。当前消息表达了稳定的身份、职责、回答偏好或长期背景
  （如持续的项目、目标、关注点）时为 true，即使同一句也在提问；
  一次性要求、临时情绪、仅引用或转述、只在历史中出现的内容为 false；
- standalone_question 只在 is_question 且依赖上下文时补全；陈述句、完整问句原样返回；
  原句超过 200 字时一律返回空字符串（调用方会退回原句）；
- reason 不超过 50 字；
- 不得引入历史里没有的信息，不得把陈述句改写成问句。"""


def _shot(payload: dict) -> str:
    """JSON 示例同时是 prompt 模板，必须把花括号转义。"""
    return json.dumps(payload, ensure_ascii=False).replace("{", "{{").replace("}", "}}")


FEW_SHOT = (
    (
        "human",
        "最近对话：\n用户：住宿标准是多少\n助手：一线城市 800 元。\n\n用户消息：那华东呢",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.94,
                "reason": "追问内部住宿标准",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": False,
                "standalone_question": "华东区的住宿标准是多少？",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：大乘期才有逆袭系统这本小说怎么样？",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.9,
                "reason": "公开作品，先查知识库",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": False,
                "standalone_question": "大乘期才有逆袭系统这本小说怎么样？",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：今天北京的天气怎么样",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "web",
                "confidence": 0.96,
                "reason": "实时天气",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": False,
                "standalone_question": "今天北京的天气怎么样？",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：我转正了吗",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.95,
                "reason": "个人记录",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": False,
                "standalone_question": "我转正了吗",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：上季度销售复盘会议纪要说了什么",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.93,
                "reason": "内部会议纪要",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": False,
                "standalone_question": "上季度销售复盘会议纪要说了什么",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：我喜欢吃板栗",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "chat",
                "confidence": 0.9,
                "reason": "个人偏好陈述",
                "is_question": False,
                "multi_hop": False,
                "memory_candidate": True,
                "standalone_question": "我喜欢吃板栗",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：公司的差旅制度是什么",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.93,
                "reason": "内部制度",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": False,
                "standalone_question": "公司的差旅制度是什么",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：北京和上海的住宿标准分别是多少",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.94,
                "reason": "对比两地的内部标准",
                "is_question": True,
                "multi_hop": True,
                "sub_questions": [
                    "北京的住宿标准是多少？",
                    "上海的住宿标准是多少？",
                ],
                "memory_candidate": False,
                "standalone_question": "北京和上海的住宿标准分别是多少",
            }
        ),
    ),
    (
        "human",
        "最近对话：无\n\n用户消息：以后回答都用表格，公司的差旅制度是什么",
    ),
    (
        "ai",
        _shot(
            {
                "intent": "kb",
                "confidence": 0.93,
                "reason": "内部制度，同时带回答偏好",
                "is_question": True,
                "multi_hop": False,
                "memory_candidate": True,
                "standalone_question": "公司的差旅制度是什么",
            }
        ),
    ),
)

PROMPT = ChatPromptTemplate.from_messages(
    [
        ("system", SYSTEM_PROMPT),
        *FEW_SHOT,
        ("human", "最近对话：\n{history}\n\n用户消息：{message}"),
    ]
)


def _build_llm() -> BaseChatModel:
    """DeepSeek 走官方集成：max_tokens 原生生效，不需要 extra_body 绕改名。"""
    return llm.chat_model(
        settings.llm_classifier_model,
        temperature=0,
        max_tokens=settings.llm_intent_max_tokens,
        timeout=settings.llm_intent_timeout_s,
        max_retries=1,
    )


# 复用同一个 runnable：它持有 httpx 连接池，每次新建等于每轮多一次 TLS 握手
@cache
def _chain_instance() -> Runnable:
    """首次调用构造并缓存分类链；构造失败不写缓存，下次调用重试。"""
    return PROMPT | _build_llm().with_structured_output(
        IntentResult, method="json_schema", include_raw=True
    )


def _history_text(history: list[dict], summary: str) -> str:
    """分类器的历史：摘要补上被压缩掉的早期事实，system 行标成背景而不是助手发言。"""
    text = format_history(history, HISTORY_CHARS)
    if summary:
        return f"历史摘要：{summary[:SUMMARY_CHARS]}\n{text}"
    return text


def _clean_sub_questions(result: IntentResult) -> IntentResult:
    """子问题只做检索计划：去空、去重、限长限量；没有有效子问题就不算多跳。"""
    if not result.multi_hop:
        result.sub_questions = []
        return result
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in result.sub_questions:
        text = raw.strip().strip('"“”「」').strip()
        if not text:
            continue
        text = " ".join(text.split())
        text = text.replace("<", "＜").replace(">", "＞")
        for marker in PLAN_MARKERS:
            text = text.replace(marker, marker.replace("[", "［"))
        text = text[:MAX_SUB_QUESTION_CHARS]
        key = "".join(text.split())
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
        if len(cleaned) >= MAX_SUB_QUESTIONS:
            break
    if len(cleaned) < 2:
        result.multi_hop = False
        result.sub_questions = []
        return result
    result.sub_questions = cleaned
    return result


@observability.observed("intent.classify", capture_input=False)
async def classify_intent(
    message: str, history: list[dict], summary: str = ""
) -> tuple[IntentResult | None, dict]:
    """调用 LangChain 结构化输出；失败返回 None，由对话层降级为 kb。"""
    observability.set_input(
        {
            "message": message,
            "summary": summary[:300],
            "history_chars": sum(len(str(item.get("content") or "")) for item in history),
        }
    )
    if settings.llm_provider == "stub":
        return fallback_intent(message), {}
    if not settings.deepseek_api_key:
        return None, {}

    try:
        result = await _chain_instance().ainvoke(
            {"history": _history_text(history, summary), "message": message},
            config=observability.langchain_config(),
        )
    except Exception as exc:  # noqa: BLE001 - 分类失败不能阻断问答
        log.warning("LangChain 意图分类失败：%s", exc)
        return None, {}

    if not isinstance(result, dict):
        return (_clean_sub_questions(result) if isinstance(result, IntentResult) else None), {}
    raw = result.get("raw")
    parsed = result.get("parsed")
    if isinstance(parsed, dict):
        try:
            parsed = IntentResult.model_validate(parsed)
        except Exception:  # noqa: BLE001 - 解析失败交给调用方降级
            parsed = None
    if not isinstance(parsed, IntentResult):
        log.warning("意图结构化输出解析失败：%s", result.get("parsing_error"))
        return None, llm.token_usage(raw)
    return _clean_sub_questions(parsed), llm.token_usage(raw)


def fallback_intent(message: str) -> IntentResult:
    """分类不可用时的保守默认：先查知识库，按问句处理。"""
    return IntentResult(
        intent="kb",
        confidence=0.3,
        reason="分类失败，先查知识库",
        is_question=True,
        multi_hop=False,
        memory_candidate=False,
        standalone_question=message[:300],
    )

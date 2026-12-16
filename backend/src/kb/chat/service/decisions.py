"""路由与记忆的规则判定：只做纯计算，不碰 IO。"""

from __future__ import annotations

from kb.chat.generation import intent as intent_service
from kb.chat.generation import urltool
from kb.chat.utils import GREETING, Decision, web_allowed
from kb.common.config import settings
from kb.memory.utils import should_extract

MAX_STANDALONE_CHARS = 200


def _rule_decision(message: str, web_mode: str) -> Decision | None:
    """只做 0 成本短路；其余交给检索结果决定。"""
    if GREETING.match(message):
        return Decision("chat", "寒暄/致谢", 1.0)
    if urltool.extract_url(message):
        # 读链接也要出网：联网关闭时退回 chat 明示，避免 web 路由却没有工具
        if web_allowed(web_mode):
            return Decision("web", "消息里给了链接", 1.0)
        return Decision("chat", "消息里给了链接，但联网未开启", 1.0)
    if web_mode != "force":
        return None
    if web_allowed(web_mode):
        return Decision("web", "用户要求强制联网", 1.0)
    return Decision("chat", "未开启联网能力", 1.0)


def _decision_from_intent(result: intent_service.IntentResult, web_mode: str) -> Decision:
    """把结构化意图映射成路由：非闲聊一律先走知识库，资料不足再由模型联网。

    分类器的 kb / web 只说明「更像哪类问题」，不决定执行路径：公开作品、人物、
    法规同样可能在用户上传的库里（例如公版书），先检索一次比直接联网更稳。
    用户的链接与强制联网仍由规则层直接走 web，不经过这里。
    """
    reason = result.reason[:200]
    plan = result.sub_questions
    if result.intent == "chat":
        return Decision("chat", reason, result.confidence)
    if not web_allowed(web_mode):
        # 联网关闭时 kb 也没有 web 工具，web 意图直接回退知识库
        suffix = "；联网未开启，改为知识库" if result.intent == "web" else ""
        return Decision("kb", f"{reason}{suffix}", result.confidence, sub_questions=plan)
    if settings.kb_web_search_enabled:
        # KB-first：允许联网时也先查库，模型判断资料不足后再调 web_search
        suffix = "；知识库优先，不足再联网" if result.intent == "web" else ""
        return Decision("kb", f"{reason}{suffix}", result.confidence, sub_questions=plan)
    return Decision(result.intent, reason, result.confidence)


def _clean_standalone(raw: str, original: str, is_question: bool) -> str:
    """只接受语义模型确认的追问补全；陈述句或过长内容退回原句。"""
    text = raw.strip().strip('"“”「」').strip()
    if not is_question or not text or len(text) > MAX_STANDALONE_CHARS:
        return original
    return text


def _allow_tools(decision: Decision) -> bool:
    """agentic：三种意图都给工具，查不查、查几次交给模型。

    闲聊也给，但只有 search_history：「上次说的那个」常常被判成 chat，
    没有历史检索就答不出来。
    """
    return True


def _memory_candidate(
    decision: Decision, result: intent_service.IntentResult | None, message: str
) -> bool:
    """是否尝试抽取记忆：语义模型的候选判定优先，正则与闲聊陈述只做兜底。"""
    if result is not None and result.memory_candidate:
        return True
    if should_extract(message):
        return True
    return bool(
        result is not None
        and decision.intent == "chat"
        and not result.is_question
        and not GREETING.match(message)
    )

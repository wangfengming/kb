import asyncio

import pytest
from pydantic import ValidationError

from kb.chat import service
from kb.chat.intent import FEW_SHOT, IntentResult, _history_text, classify_intent, fallback_intent
from kb.chat.utils import (
    GREETING,
    MAX_HISTORY_CHARS,
    SYSTEM_CHAT,
    SYSTEM_KB,
    estimate_tokens,
    format_history,
    history_turns,
    history_turns_by_tokens,
    system_prompt,
)
from kb.common.config import settings


def test_history_turns_keep_order_and_budget():
    long_content = "x" * (MAX_HISTORY_CHARS // 2)
    history = [{"role": "user", "content": long_content, "route": None} for _ in range(6)]
    kept = history_turns(history)
    # 超预算从头丢，只保留最近的几条
    assert 0 < len(kept) < 6


def test_history_turns_preserve_roles():
    history = [
        {"role": "user", "content": "住宿标准是多少", "route": None},
        {"role": "assistant", "content": "一线城市 800 元", "route": "kb"},
    ]
    kept = history_turns(history)
    assert [item["role"] for item in kept] == ["user", "assistant"]


def test_history_turns_respects_custom_budget():
    history = [
        {"role": "user", "content": "很长的历史" * 100, "route": None},
        {"role": "user", "content": "最近一句", "route": None},
    ]
    kept = history_turns(history, max_chars=40)
    assert [item["content"] for item in kept] == ["最近一句"]


def test_history_turns_by_tokens_keeps_recent_within_budget():
    history = [
        {"role": "user", "content": "旧" * 100, "route": None},
        {"role": "user", "content": "新", "route": None},
    ]
    kept = history_turns_by_tokens(history, max_tokens=10)
    assert [item["content"] for item in kept] == ["新"]


def test_estimate_tokens_is_conservative_for_chinese():
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("中文") == 2


def test_format_history_keeps_recent_lines():
    history = [
        {"role": "user", "content": "第一问", "route": None},
        {"role": "assistant", "content": "第一答", "route": "kb"},
    ]
    text = format_history(history)
    assert "用户：第一问" in text
    assert text.index("用户：第一问") < text.index("助手：第一答")


def test_tool_prompts_do_not_assume_asker_identity():
    for intent in ("kb", "web"):
        prompt = system_prompt(intent)
        assert "你不知道提问者是谁" in prompt
        assert "系统已提供当前用户身份" in prompt
        assert "不能推断那就是提问者" in prompt


def test_kb_prompt_requires_parallel_statement_on_conflicting_fields():
    assert "字段之间互相矛盾时并列陈述" in SYSTEM_KB


def test_chat_prompt_forbids_unverified_facts():
    assert "可核实事实" in SYSTEM_CHAT
    assert "不要编造" in SYSTEM_CHAT
    assert "不确定" in SYSTEM_CHAT
    assert "数学计算" in SYSTEM_CHAT


def test_kb_prompt_routes_facts_by_source():
    assert "公开作品" in SYSTEM_KB
    assert "个人人事记录" in SYSTEM_KB
    assert "已经附了资料" in SYSTEM_KB


def test_prompts_declare_capability_boundary():
    """三套提示词都声明信息来源，避免模型编造文件读取能力。"""
    for prompt in (SYSTEM_CHAT, SYSTEM_KB, system_prompt("web")):
        assert "信息来源" in prompt
        assert "知识库文档片段" in prompt
        assert "文件还没上传时" in prompt
        assert "不是能操作电脑的通用 Agent" not in prompt


def test_intent_result_rejects_unknown_intent():
    with pytest.raises(ValidationError):
        IntentResult(
            intent="document",
            confidence=0.9,
            reason="x",
            is_question=True,
            multi_hop=False,
            memory_candidate=False,
            standalone_question="x",
        )


def test_fallback_intent_is_usable():
    result = fallback_intent("住宿标准是多少")

    assert result.intent == "kb"
    assert result.multi_hop is False
    assert result.standalone_question == "住宿标准是多少"


def test_classify_intent_in_stub_uses_fallback(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "stub")

    result, usage = asyncio.run(classify_intent("住宿标准是多少", []))

    assert result is not None
    assert result.intent == "kb"
    assert usage == {}


def test_intent_prompt_contains_few_shot_boundaries():
    text = "\n".join(str(item) for item in FEW_SHOT)
    assert "那华东呢" in text
    assert "大乘期才有逆袭系统" in text
    assert "我转正了吗" in text
    assert "我喜欢吃板栗" in text
    assert "以后回答都用表格" in text
    # 读取整份文档的工具不存在时不能保留对应示例，否则等于教模型一个假能力
    assert "帮我读一下上传的" not in text


def test_greeting_matches_common_variants():
    assert GREETING.match("在吗？")
    assert GREETING.match("你好?")
    assert GREETING.match("谢谢！")
    assert GREETING.match("多谢！")
    assert GREETING.match("hi there")
    assert not GREETING.match("你好，公司差旅制度是什么")
    assert not GREETING.match("多谢，那华东呢")
    assert not GREETING.match("hi there，帮我查下制度")


def test_intent_history_includes_summary_and_labels_system_as_background():
    history = [{"role": "system", "content": "## 长期记忆更新\n- [新增] 用户叫王风鸣"}]

    text = _history_text(history, "早先确认过差旅标准")

    assert "历史摘要：早先确认过差旅标准" in text
    assert "背景（长期记忆）：" in text


def test_clean_standalone_only_accepts_semantic_questions():
    rewritten = service._clean_standalone("华东区的住宿标准是多少？", "那华东呢", True)
    assert rewritten == "华东区的住宿标准是多少？"
    assert service._clean_standalone("我喜欢吃板栗吗？", "我喜欢吃板栗", False) == "我喜欢吃板栗"

from kb.chat.utils import (
    MAX_HISTORY_CHARS,
    SYSTEM_KB,
    format_history,
    history_turns,
    is_followup,
    system_prompt,
)


def test_short_message_is_followup():
    assert is_followup("那华东呢")
    assert is_followup("还有吗")


def test_referential_long_message_is_followup():
    assert is_followup("那我们上个月提到的那个住宿报销标准具体是怎么规定来着")


def test_standalone_long_message_is_not_followup():
    assert not is_followup("请列出差旅报销制度里关于住宿标准的所有条款和例外情形")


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

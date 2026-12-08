from kb.chat.utils import (
    MAX_HISTORY_CHARS,
    SYSTEM_CHAT,
    SYSTEM_KB,
    UNDERSTAND_PROMPT,
    format_history,
    history_turns,
    system_prompt,
)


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


def test_chat_prompt_forbids_unverified_facts():
    assert "可核实事实" in SYSTEM_CHAT
    assert "不要编造" in SYSTEM_CHAT
    assert "不确定" in SYSTEM_CHAT
    assert "数学计算" in SYSTEM_CHAT


def test_understand_prompt_routes_facts_by_source():
    assert "公开作品" in UNDERSTAND_PROMPT
    assert "个人人事记录" in UNDERSTAND_PROMPT

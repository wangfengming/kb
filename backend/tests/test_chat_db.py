"""chat db 层纯函数回归：ILIKE 模式转义。"""

from kb.chat.db import _like_pattern


def test_like_pattern_escapes_wildcards() -> None:
    """用户输入的 % / _ / \\ 只按字面量匹配，不退化为通配符。"""
    assert _like_pattern("100%_") == r"%100\%\_%"
    assert _like_pattern(r"a\b") == r"%a\\b%"


def test_like_pattern_empty_keeps_no_filter() -> None:
    """空白关键词返回空串，SQL 里靠 $2='' 走"不过滤"分支。"""
    assert _like_pattern("") == ""
    assert _like_pattern("   ") == ""

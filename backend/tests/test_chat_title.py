"""会话标题派生：首条提问里的 markdown 标记不能进侧栏。"""

import asyncio

from kb.chat import conversation_index, conversations, conversations_db
from kb.chat.conversations import derive_title


def test_plain_message_is_unchanged():
    assert derive_title("住宿标准是多少") == "住宿标准是多少"


def test_strips_block_markers_and_collapses_lines():
    message = "# 报销\n\n> 制度这么写的\n- 交通费\n1. 住宿费\n\n---\n"
    assert derive_title(message) == "报销 制度这么写的 交通费 住宿费"


def test_strips_inline_markers():
    message = "**重点**：`docker compose up` 报错，看 [文档](https://x.dev/a_b_c)"
    assert derive_title(message) == "重点：docker compose up 报错，看 文档"


def test_keeps_text_that_only_looks_like_markdown():
    message = "snake_case 和 2 * 3 还有 a|b"
    assert derive_title(message) == "snake_case 和 2 * 3 还有 a|b"


def test_fence_content_is_kept_but_fence_lines_are_not():
    assert derive_title("```python\nprint(1)\n```\n再看看") == "print(1) 再看看"


def test_table_keeps_cell_text_and_drops_separator_row():
    message = "| 项目 | 标准 |\n|---|---|\n| 住宿 | 500 |"
    assert derive_title(message) == "项目 标准 住宿 500"


def test_image_keeps_alt_text():
    assert derive_title("![架构图](https://x.dev/a.png) 说明") == "架构图 说明"


def test_strips_emphasis_and_strike():
    assert derive_title("*斜体* 和 ~~删除~~ 和 __加粗__") == "斜体 和 删除 和 加粗"


def test_strips_emphasis_touching_chinese_text():
    assert derive_title("中文*重点*内容") == "中文重点内容"


def test_ensure_conversation_stores_derived_title(monkeypatch):
    """派生发生在落库之前：库里、ES 里、推给前端的都是清洗后的标题。"""
    stored: list[str] = []

    async def fake_ensure(conv_id: str | None, title: str) -> tuple[str, str | None]:
        stored.append(title)
        return "c1", title

    async def no_index(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(conversations_db, "ensure_conversation", fake_ensure)
    monkeypatch.setattr(conversation_index, "index_title", no_index)

    async def run() -> str | None:
        _conv_id, title = await conversations.ensure_conversation(None, "## 报销 **标准**")
        await asyncio.sleep(0.01)
        return title

    assert asyncio.run(run()) == "报销 标准"
    assert stored == ["报销 标准"]


def test_message_with_only_markers_falls_back_to_unnamed(monkeypatch):
    async def fake_ensure(conv_id: str | None, title: str) -> tuple[str, str | None]:
        assert title == "未命名会话"
        return "c1", title

    async def no_index(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(conversations_db, "ensure_conversation", fake_ensure)
    monkeypatch.setattr(conversation_index, "index_title", no_index)

    async def run() -> str:
        conv_id, _title = await conversations.ensure_conversation(None, "---")
        await asyncio.sleep(0.01)
        return conv_id

    assert asyncio.run(run()) == "c1"


def test_existing_conversation_returns_no_title(monkeypatch):
    """已存在的会话不改标题，也不写索引。"""

    async def fake_ensure(conv_id: str | None, title: str) -> tuple[str, str | None]:
        return str(conv_id), None

    async def should_not_index(*args: object, **kwargs: object) -> None:
        raise AssertionError("已存在的会话不该重写标题索引")

    monkeypatch.setattr(conversations_db, "ensure_conversation", fake_ensure)
    monkeypatch.setattr(conversation_index, "index_title", should_not_index)

    assert asyncio.run(conversations.ensure_conversation("c1", "## 新问题")) == ("c1", None)

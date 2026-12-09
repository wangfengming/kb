import asyncio

import pytest
from pydantic import ValidationError

from kb.common.config import settings
from kb.memory.extract import ExtractedMemories, extract_drafts
from kb.memory.service import Memory
from kb.memory.utils import (
    parse_drafts,
    render_existing,
    render_for_prompt,
    should_extract,
    summary,
)


def test_extraction_gate_needs_self_disclosure():
    assert should_extract("记住，以后回答先给结论")
    assert should_extract("我是做前端的")
    assert not should_extract("差旅报销标准是多少")


def test_parse_drafts_ignores_surrounding_text():
    raw = (
        "好的，结果如下：\n"
        '{"memories": [{"kind": "preference", "content": "用户希望先看结论"}]}'
        "\n以上。"
    )
    drafts = parse_drafts(raw)
    assert len(drafts) == 1
    assert drafts[0].kind == "preference"
    assert drafts[0].replace_id is None


def test_parse_drafts_drops_invalid_items():
    raw = """{"memories": [
        {"kind": "preference", "content": "好"},
        {"kind": "unknown", "content": "用户是一名前端开发"},
        {"kind": "profile", "content": "用户负责报销流程吗？"},
        {"kind": "profile", "content": "用户是一名前端开发"}
    ]}"""
    drafts = parse_drafts(raw)
    assert [draft.content for draft in drafts] == ["用户是一名前端开发"]


def test_replace_id_must_be_known():
    raw = """{"memories": [
        {"kind": "preference", "content": "用户希望回答用表格", "replace_id": "not-known"}
    ]}"""
    assert parse_drafts(raw, {"real-id"})[0].replace_id is None
    assert parse_drafts(raw, {"not-known"})[0].replace_id == "not-known"


def test_replace_id_dropped_without_known_ids():
    raw = '{"memories": [{"kind": "profile", "content": "用户叫风鸣。", "replace_id": "made-up"}]}'
    assert parse_drafts(raw)[0].replace_id is None


def test_render_empty_memories_adds_nothing():
    assert render_for_prompt([]) == ""
    assert render_existing([]) == "（暂无）"


def test_parse_drafts_accepts_structured_payload():
    payload = {"memories": [{"kind": "context", "content": "用户在做知识库项目"}]}

    drafts = parse_drafts(payload)

    assert [draft.kind for draft in drafts] == ["context"]


def test_extract_schema_rejects_unknown_kind():
    with pytest.raises(ValidationError):
        ExtractedMemories.model_validate(
            {"memories": [{"kind": "unknown", "content": "用户在做知识库项目"}]}
        )


def test_extract_drafts_skips_model_in_stub(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "stub")

    assert asyncio.run(extract_drafts("我喜欢吃板栗", "（无）", "（暂无）")) == {}


def test_profile_memories_render_as_asker_identity():
    items = [
        Memory("1", "profile", "用户的名字是风鸣。"),
        Memory("2", "preference", "用户希望先看结论。"),
    ]
    text = render_for_prompt(items)
    assert "当前用户身份" in text
    assert "就是提问者本人的记录" in text
    assert "用户的名字是风鸣" in text
    # 偏好仍然只调表达，不能当文档事实
    assert "不是文档事实依据" in text


def test_preference_only_is_not_identity():
    text = render_for_prompt([Memory("1", "preference", "用户希望先看结论。")])
    assert "当前用户身份" not in text
    assert "不是文档事实依据" in text


def test_summary_counts_kinds():
    items = [
        Memory("1", "preference", "用户希望回答先给结论"),
        Memory("2", "preference", "用户希望回答用表格"),
        Memory("3", "profile", "用户是一名前端开发"),
    ]
    assert "命中 3 条" in summary(items)
    assert "偏好 2 条" in summary(items)
    assert "画像 1 条" in summary(items)

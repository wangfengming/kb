import asyncio
from types import SimpleNamespace

from kb.chat import context, conversations_db, service
from kb.chat.intent import IntentResult
from kb.chat.utils import Decision, Trace, format_user_context, memory_updates_text
from kb.common.config import settings
from kb.memory.service import Memory
from kb.retrieval.retrieval import SearchOutcome


def test_rule_decision_short_circuits_greeting_and_url():
    assert service._rule_decision("你好", "off").intent == "chat"
    assert service._rule_decision("看下 https://example.com", "off").intent == "web"
    assert service._rule_decision("住宿标准", "off") is None


def test_decide_prefers_kb_when_search_has_hits():
    decision = service._decide(SearchOutcome([object()], "命中 1 段"), "off")
    assert decision.intent == "kb"
    assert "命中 1 段" in decision.reason


def test_decide_falls_back_to_chat_without_hits():
    decision = service._decide(SearchOutcome([], "没有命中"), "off")
    assert decision.intent == "chat"


def test_decision_from_intent_falls_back_web_to_kb_when_offline():
    result = IntentResult(
        intent="web",
        confidence=0.9,
        reason="公开信息",
        is_question=True,
        multi_hop=False,
        memory_candidate=False,
        standalone_question="今天有什么新闻？",
    )
    decision = service._decision_from_intent(result, "off")
    assert decision.intent == "kb"
    assert "联网未开启" in decision.reason


def _intent(multi_hop: bool) -> IntentResult:
    return IntentResult(
        intent="kb",
        confidence=0.9,
        reason="内部资料",
        is_question=True,
        multi_hop=multi_hop,
        memory_candidate=False,
        standalone_question="住宿标准是多少",
    )


def test_allow_tools_only_when_model_says_multi_hop_or_no_hits():
    decision = Decision("kb", "命中", 0.7)
    assert not service._allow_tools(decision, [object()], _intent(False))
    assert service._allow_tools(decision, [object()], _intent(True))
    assert service._allow_tools(decision, [], _intent(False))
    assert service._allow_tools(Decision("web", "联网", 1.0), [object()], None)


def test_memory_candidate_prefers_semantic_flag():
    decision = Decision("kb", "命中", 0.7)
    message = "回答尽量用表格，差旅标准是多少"
    plain = _intent(False)

    assert not service._memory_candidate(decision, plain, message)
    assert service._memory_candidate(
        decision, plain.model_copy(update={"memory_candidate": True}), message
    )


def test_memory_candidate_falls_back_to_regex_and_chat_statement():
    decision = Decision("kb", "命中", 0.7)
    assert service._memory_candidate(decision, _intent(False), "记住，以后先给结论")

    chat = Decision("chat", "闲聊", 0.9)
    statement = _intent(False).model_copy(update={"intent": "chat", "is_question": False})
    assert service._memory_candidate(chat, statement, "我平时都住汉庭")
    assert not service._memory_candidate(chat, statement, "你好")

    # 规则短路（result=None）不猜用户是否在陈述，交给正则兜底
    assert not service._memory_candidate(Decision("web", "链接", 1.0), None, "看下这个 https://x")


def test_maybe_summarize_triggers_on_token_watermark(monkeypatch):
    # db 层返回 SQLAlchemy Row（属性访问），mock 对齐同一语义
    rows = [
        SimpleNamespace(
            id=index,
            role="user" if index % 2 else "assistant",
            content="内容" * 200,
        )
        for index in range(1, 7)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    async def fake_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
        assert "较早对话" in prompt
        return "较早对话的摘要"

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(context.providers, "complete_text", fake_text)
    monkeypatch.setattr(settings, "summary_source_messages", 5)
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 10)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 10_000)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 1)
    monkeypatch.setattr(settings, "context_target_tokens", 100)
    monkeypatch.setattr(settings, "summary_max_chars", 100)

    result, upto = asyncio.run(context.maybe_summarize("conv", "", 0, ""))
    assert result == "较早对话的摘要"
    # 最近 2 条保留原文，进入摘要的最后一条是 id=4
    assert upto == 4
    assert saved == {"summary": "较早对话的摘要", "upto": 4}


def test_maybe_summarize_ignores_many_short_turns(monkeypatch):
    rows = [
        SimpleNamespace(id=index, role="user" if index % 2 else "assistant", content="短")
        for index in range(1, 21)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 1)

    result, upto = asyncio.run(context.maybe_summarize("conv", "", 0, ""))

    assert (result, upto) == ("", 0)
    assert saved == {}


def test_maybe_summarize_counts_memory_updates(monkeypatch):
    """记忆差量压缩不掉但常驻上下文：它单独把水位顶过去时也必须触发压缩。"""
    rows = [
        SimpleNamespace(id=index, role="user" if index % 2 else "assistant", content="短")
        for index in range(1, 5)
    ]
    saved: dict[str, object] = {}

    async def fake_load(conv_id: str, upto: int):
        return rows

    async def fake_save(conv_id: str, summary: str, upto: int) -> None:
        saved.update({"summary": summary, "upto": upto})

    async def fake_text(prompt: str, model: str | None = None, max_tokens: int = 128) -> str:
        return "较早对话的摘要"

    monkeypatch.setattr(context.db, "load_retained_messages", fake_load)
    monkeypatch.setattr(context.conversations_db, "save_summary_state", fake_save)
    monkeypatch.setattr(context.providers, "complete_text", fake_text)
    # 尾部 0 轮也要能压：rows[:-0] 会切成空列表，是这类边界最容易踩的写法
    monkeypatch.setattr(settings, "summary_raw_tail_turns", 0)
    monkeypatch.setattr(settings, "summary_min_new_turns", 1)
    monkeypatch.setattr(settings, "summary_source_messages", 10)
    monkeypatch.setattr(settings, "summary_max_chars", 100)
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 50)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 10_000)
    monkeypatch.setattr(settings, "context_target_tokens", 100)

    # 对话本身只有 4 个字，够不上 50，不该触发
    assert asyncio.run(context.maybe_summarize("conv", "", 0, "")) == ("", 0)
    assert saved == {}

    result, upto = asyncio.run(context.maybe_summarize("conv", "", 0, "记忆" * 50))
    assert result == "较早对话的摘要"
    assert upto == 4


def test_memory_sync_commits_update_and_state_together(monkeypatch):
    """新增记忆必须作为一条差量落库，且 seen 与差量一起推进。"""
    snapshot = {"m1": {"kind": "preference", "content": "用户希望先看结论"}}
    calls: dict[str, object] = {}

    async def fake_load(conv_id: str):
        return snapshot, dict(snapshot)

    async def fake_all_map():
        return {
            "m1": Memory("m1", "preference", "用户希望先看结论"),
            "m2": Memory("m2", "profile", "用户叫王风鸣"),
        }

    async def fake_add(conv_id: str, delta: dict, snapshot_arg: dict, seen: dict) -> None:
        calls.update({"conv_id": conv_id, "delta": delta, "snapshot": snapshot_arg, "seen": seen})

    monkeypatch.setattr(service.conversations_db, "load_memory_state", fake_load)
    monkeypatch.setattr(service.memory_service, "all_map", fake_all_map)
    monkeypatch.setattr(service.conversations_db, "add_memory_update", fake_add)

    _, update = asyncio.run(
        service._sync_memory_context("conv", [Memory("m2", "profile", "用户叫王风鸣")])
    )

    assert "[新增] 用户叫王风鸣" in update
    assert calls["delta"]["m2"] == {"kind": "profile", "content": "用户叫王风鸣"}
    assert set(calls["seen"]) == {"m1", "m2"}


def test_memory_patch_overwrites_same_id_and_keeps_snapshot_value():
    """同一记忆改多次只留一条；from 始终是快照里的值，不被中间值覆盖。"""
    first = conversations_db._merge_memory_patch(
        {}, {"m1": {"kind": "preference", "content": "住杭州", "from": "住上海"}}
    )
    again = conversations_db._merge_memory_patch(
        first, {"m1": {"kind": "preference", "content": "住南京", "from": "住杭州"}}
    )

    assert list(again) == ["m1"]
    assert again["m1"]["content"] == "住南京"
    assert again["m1"]["from"] == "住上海"


def test_memory_patch_keeps_added_items_and_drops_reverts():
    """中途新增的条目一直是"新增"；改回快照里的值等于没改，不留条目。"""
    added = conversations_db._merge_memory_patch(
        {}, {"m2": {"kind": "profile", "content": "王风鸣"}}
    )
    updated = conversations_db._merge_memory_patch(
        added, {"m2": {"kind": "profile", "content": "王风鸣老师", "from": "王风鸣"}}
    )

    assert updated["m2"]["content"] == "王风鸣老师"
    assert not updated["m2"].get("from")
    assert "[新增] 王风鸣老师" in memory_updates_text(updated)

    reverted = conversations_db._merge_memory_patch(
        {"m1": {"kind": "preference", "content": "住杭州", "from": "住上海"}},
        {"m1": {"kind": "preference", "content": "住上海", "from": "住杭州"}},
    )
    assert reverted == {}
    assert memory_updates_text(reverted) == ""


def test_memory_updates_text_marks_changes_and_is_stable():
    patch = {
        "b": {"kind": "profile", "content": "用户叫王风鸣"},
        "a": {"kind": "preference", "content": "住杭州", "from": "住上海"},
        "c": {"kind": "context", "content": "用户偏好表格", "deleted": True},
    }

    text = memory_updates_text(patch)

    assert "- [更新] 住杭州（原为：住上海）" in text
    assert "- [新增] 用户叫王风鸣" in text
    assert "- [删除] 用户偏好表格" in text
    # 键排序固定：同一份补丁必须渲染出同一段文本，否则前缀缓存会无故失效
    assert text == memory_updates_text(dict(reversed(list(patch.items()))))
    assert memory_updates_text({}) == ""


def test_memory_context_keeps_user_lines_only():
    history = [
        {"role": "user", "content": "我喜欢看小说", "route": None},
        {"role": "assistant", "content": "文档里的内容", "route": "kb"},
    ]
    context = format_user_context(history)
    assert "我喜欢看小说" in context
    assert "文档里的内容" not in context


class _DoneTask:
    def __init__(self, result: tuple[int, int]) -> None:
        self._result = result

    def done(self) -> bool:
        return True

    def cancelled(self) -> bool:
        return False

    def result(self) -> tuple[int, int]:
        return self._result


def test_memory_step_reports_saved_count():
    trace = Trace()
    service._settle_memory(_DoneTask((1, 0)), trace)  # type: ignore[arg-type]
    assert "新增 1 条" in (trace.steps[-1].detail or "")


def test_memory_step_says_pending_when_task_not_finished():
    class Pending:
        def done(self) -> bool:
            return False

    trace = Trace()
    service._settle_memory(Pending(), trace)  # type: ignore[arg-type]
    assert "后台整理中" in (trace.steps[-1].detail or "")


def test_memory_step_handles_cancelled_task():
    class Cancelled:
        def done(self) -> bool:
            return True

        def cancelled(self) -> bool:
            return True

    trace = Trace()
    service._settle_memory(Cancelled(), trace)  # type: ignore[arg-type]
    assert "已取消" in (trace.steps[-1].detail or "")

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from kb.chat.db import messages as messages_db
from kb.chat.service import usage
from kb.chat.utils import estimate_tokens
from kb.common.config import settings
from kb.memory.service import Memory
from kb.memory.utils import render_for_prompt


def test_merge_usage_sums_agent_rounds_and_intent_call():
    merged = usage.merge_usage(
        {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 60},
        {
            "prompt_tokens": 300,
            "completion_tokens": 50,
            "total_tokens": 350,
            "prompt_cache_hit_tokens": 200,
            "prompt_cache_miss_tokens": 100,
        },
    )

    assert merged["prompt_tokens"] == 400
    assert merged["completion_tokens"] == 60
    assert merged["total_tokens"] == 460
    assert merged["prompt_cache_hit_tokens"] == 260
    # 第一段没给 miss，用 100-60 补出来
    assert merged["prompt_cache_miss_tokens"] == 140


def test_merge_usage_ignores_unknown_and_non_int_values():
    merged = usage.merge_usage(
        {"prompt_tokens": True, "completion_tokens": "10", "prompt_cache_hit_tokens": 0},
        None,
        {"prompt_tokens": 8},
    )

    assert merged["prompt_tokens"] == 8
    assert merged["completion_tokens"] == 0
    assert merged["prompt_cache_miss_tokens"] == 8


def test_context_payload_reports_distance_to_compaction(monkeypatch):
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 100)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 400)

    payload = usage.context_payload("摘要", "", ["abcd", "中文"])

    assert payload["used_tokens"] == 5
    assert payload["compaction_at_tokens"] == 100
    assert payload["hard_ceiling_tokens"] == 400
    assert payload["remaining_tokens"] == 95
    assert payload["ratio"] == 0.05


def test_context_payload_counts_memory_block(monkeypatch):
    """记忆块压缩不掉、常驻上下文，必须算进占用，否则水位显示比实际低。"""
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 100)

    payload = usage.context_payload("摘要", "记忆", [])

    assert payload["used_tokens"] == 4
    assert payload["remaining_tokens"] == 96


def test_context_payload_does_not_hide_overflow(monkeypatch):
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 10)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 40)

    payload = usage.context_payload("中" * 25, "", [])

    assert payload["used_tokens"] == 25
    assert payload["remaining_tokens"] == 0
    assert payload["ratio"] == 2.5


def test_cumulative_payload_computes_cache_hit_rate():
    payload = usage.cumulative_payload(
        {
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_hit_tokens": 750,
            "cache_miss_tokens": 250,
        }
    )

    assert payload["input_tokens"] == 1000
    assert payload["output_tokens"] == 200
    assert payload["cache_hit_ratio"] == 0.75


def test_cumulative_payload_without_usage_is_all_zero():
    payload = usage.cumulative_payload(None)

    assert payload["input_tokens"] == 0
    assert payload["cache_hit_ratio"] == 0.0


def test_record_skips_empty_usage(monkeypatch):
    called: list[tuple[str, dict]] = []

    async def fake_add(conv_id: str, payload: dict) -> None:
        called.append((conv_id, payload))

    monkeypatch.setattr(usage.db, "add_usage", fake_add)

    asyncio.run(usage.record("conv", {}))
    asyncio.run(usage.record("conv", {"prompt_tokens": 0, "completion_tokens": 0}))

    assert called == []


def test_record_forwards_background_usage(monkeypatch):
    called: list[tuple[str, dict]] = []

    async def fake_add(conv_id: str, payload: dict) -> None:
        called.append((conv_id, payload))

    monkeypatch.setattr(usage.db, "add_usage", fake_add)
    payload = {"prompt_tokens": 10, "completion_tokens": 2}

    asyncio.run(usage.record("conv", payload))

    assert called == [("conv", payload)]


def test_add_usage_skips_missing_conversation(monkeypatch):
    """后台任务比会话删除晚结束时，不能留下孤儿用量。"""

    class Conn:
        async def scalar(self, stmt: object) -> None:
            return None

        async def execute(self, stmt: object) -> None:
            raise AssertionError("会话不存在时不应写用量")

    @asynccontextmanager
    async def fake_begin():
        yield Conn()

    monkeypatch.setattr(messages_db, "begin_conn", fake_begin)

    asyncio.run(messages_db.add_usage("missing", {"prompt_tokens": 1}))


def test_snapshot_returns_none_when_conversation_missing(monkeypatch):
    async def fake_context(conv_id: str):
        return None

    async def fake_usage(conv_id: str):
        return None

    monkeypatch.setattr(usage.db, "load_usage_context", fake_context)
    monkeypatch.setattr(usage.db, "load_usage", fake_usage)

    assert asyncio.run(usage.snapshot("missing")) is None


def test_usage_context_reads_retained_messages_in_time_order(monkeypatch):
    """消息按 id DESC 取最近 N 条，返回前要反转成时间正序。"""

    class _Result:
        def __init__(self, rows: list) -> None:
            self._rows = rows

        def one_or_none(self):
            return self._rows[0] if self._rows else None

        def fetchall(self) -> list:
            return self._rows

    class _Conn:
        async def execute(self, stmt: object, params: dict | None = None) -> _Result:
            return pending.pop(0)

    @asynccontextmanager
    async def fake_conn():
        yield _Conn()

    conv = SimpleNamespace(summary=None, memory_ids=None, summary_upto=0)
    # 数据库按 id DESC 返回：先答后问
    pending = [
        _Result([conv]),
        _Result([SimpleNamespace(content="答"), SimpleNamespace(content="问")]),
    ]
    monkeypatch.setattr(messages_db, "get_conn", fake_conn)

    summary, memory_ids, contents = asyncio.run(messages_db.load_usage_context("conv"))

    assert (summary, memory_ids, contents) == ("", [], ["问", "答"])


def test_snapshot_combines_context_and_cumulative(monkeypatch):
    monkeypatch.setattr(settings, "context_high_watermark_tokens", 100)
    monkeypatch.setattr(settings, "context_hard_ceiling_tokens", 400)
    items = [Memory("m1", "preference", "住杭州")]

    async def fake_context(conv_id: str):
        return "摘要", ["m1"], ["中文"]

    async def fake_by_ids(memory_ids: list[str]):
        assert memory_ids == ["m1"]
        return items

    async def fake_usage(conv_id: str):
        return {
            "input_tokens": 10,
            "output_tokens": 2,
            "cache_hit_tokens": 5,
            "cache_miss_tokens": 5,
        }

    monkeypatch.setattr(usage.db, "load_usage_context", fake_context)
    monkeypatch.setattr(usage.db, "load_usage", fake_usage)
    monkeypatch.setattr(usage.memory_service, "by_ids", fake_by_ids)

    snapshot = asyncio.run(usage.snapshot("conv"))

    assert snapshot is not None
    assert snapshot["context"]["used_tokens"] == 2 + estimate_tokens(render_for_prompt(items)) + 2
    assert snapshot["cumulative"]["cache_hit_ratio"] == 0.5

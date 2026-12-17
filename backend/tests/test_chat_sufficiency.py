"""检索充分性：只认代码算得出来的事实，不做语义打分。"""

import asyncio
from types import SimpleNamespace

from kb.chat.generation import agent, tools
from kb.chat.generation.evidence import Citations
from kb.chat.generation.sufficiency import RetrievalFact, RetrievalLedger, check
from kb.chat.utils import ChatRequest, Decision, Trace
from kb.retrieval.types import Hit, SearchOutcome


def _fact(query: str, hits: int, *, read: bool = False) -> RetrievalFact:
    return RetrievalFact(query=query, hits=hits, is_document_read=read)


def test_zero_hits_blocks_silent_answer():
    assert check([_fact("报销制度", 0)], [], []) == "本轮没有命中任何切片"


def test_hits_without_plan_is_sufficient():
    assert check([_fact("报销制度", 2)], [], []) is None


def test_zero_hits_with_successful_document_read_is_quiet():
    """整篇读取拿到了证据，就不再单看某一次检索的 0 命中。"""
    assert check([_fact("制度", 0), _fact("", 1, read=True)], [], []) is None


def test_repeated_query_is_reported():
    earlier = [_fact("北京住宿标准", 1)]

    assert check([_fact(" 北京住宿标准 ", 1)], earlier, []) == "同一条查询已经查过"
    assert check([_fact("北京 住宿标准", 1)], earlier, []) is None


def test_document_read_counts_as_plan_action():
    current = [_fact("北京住宿", 1), _fact("", 1, read=True)]

    assert check(current, [], ["北京住宿标准", "报销时限"]) is None


def test_plan_shortfall_is_reported():
    reason = check([_fact("北京住宿", 1)], [], ["一户", "二户", "三户"])

    assert reason == "计划有 3 个子问题，目前只发起 1 次检索、拿到 1 处证据"


def test_same_query_on_different_documents_is_not_a_duplicate():
    """同一句查询读两篇文档是两次动作，不该被当成重复检索。"""
    earlier = [_fact("结局", 1, read=True)]

    assert check([_fact("结局", 1, read=True)], earlier, []) is None


def test_zero_hit_document_search_is_reported():
    """文档内检索也没命中时，不能因为「读过文档」就把不充分藏起来。"""
    current = [_fact("制度", 0), _fact("结局", 0, read=True)]

    assert check(current, [], []) == "本轮没有命中任何切片"


def test_plan_covered_by_one_query_is_quiet():
    """一条对比查询同时命中两边时，证据密度够，不再逼模型补查。"""
    assert check([_fact("北京和上海住宿", 2)], [], ["北京", "上海"]) is None


def test_plan_shortfall_is_quiet_when_only_web_ran():
    """联网轮次不产生知识库动作，计划覆盖交给联网自己保证。"""
    assert check([], [], ["一户", "二户"]) is None


def test_knowledge_tool_records_fact(monkeypatch):
    async def fake_search(query, doc_ids, *, limit, follow_up=False):
        return SearchOutcome([], "没有命中")

    monkeypatch.setattr(tools, "search_documents", fake_search)
    ledger = RetrievalLedger()

    tool = tools.build(Citations(), None, ledger)["search_knowledge"]
    asyncio.run(tool.coroutine("报销制度"))

    assert ledger.facts == [RetrievalFact(query="报销制度", hits=0, limit=6)]


def test_repeated_query_reuses_previous_result(monkeypatch):
    """首尾空白去掉后发给检索层，复用键与实际请求保持一致。"""
    calls: list[str] = []

    async def fake_search(query, doc_ids, *, limit, follow_up=False):
        calls.append(query)
        return SearchOutcome([], "没有命中")

    monkeypatch.setattr(tools, "search_documents", fake_search)
    ledger = RetrievalLedger()
    memo = tools.RetrievalMemo()
    tool = tools.build(Citations(), None, ledger, memo)["search_knowledge"]

    async def run_twice() -> tuple[str, str, str]:
        first, _ = await tool.coroutine(" 报销制度 \n")
        second, summary = await tool.coroutine("报销制度")
        return first, second, summary

    first, second, summary = asyncio.run(run_twice())

    assert calls == ["报销制度"]
    assert first == "没有命中任何切片"
    assert "上次没有可用证据" in second
    assert "上次命中 0 段" in summary
    assert ledger.facts == [RetrievalFact(query="报销制度", hits=0, limit=6)]


def test_query_with_larger_top_k_is_a_new_retrieval_request(monkeypatch):
    calls: list[int] = []

    async def fake_search(query, doc_ids, *, limit, follow_up=False):
        calls.append(limit)
        hits = [
            Hit(i, "doc", "报销制度", None, None, f"报销条款 {i}", None, 0.8) for i in range(limit)
        ]
        return SearchOutcome(hits, f"命中 {limit} 段", reranked=True)

    monkeypatch.setattr(tools, "search_documents", fake_search)
    ledger = RetrievalLedger()
    tool = tools.build(Citations(), None, ledger, tools.RetrievalMemo())["search_knowledge"]

    asyncio.run(tool.coroutine("报销制度", top_k=1))
    text, _ = asyncio.run(tool.coroutine("报销制度", top_k=2))

    assert calls == [1, 2]
    assert "报销条款 1" in text
    assert check(ledger.facts[1:], ledger.facts[:1], []) is None


def test_expanding_top_k_still_counts_as_one_query_for_plan_coverage():
    current = [RetrievalFact(query="报销制度", hits=1, limit=2)]
    earlier = [RetrievalFact(query="报销制度", hits=0, limit=1)]

    reason = check(current, earlier, ["报销", "住宿"])

    assert reason == "计划有 2 个子问题，目前只发起 1 次检索、拿到 1 处证据"


def test_full_document_read_records_action(monkeypatch):
    row = SimpleNamespace(id="d1", name="制度.pdf", markdown="正文")

    async def fake_find(name, doc_ids):
        return row

    monkeypatch.setattr(tools.documents_db, "find_markdown_by_name", fake_find)
    ledger = RetrievalLedger()
    tool = tools.build(Citations(), None, ledger)["read_document"]

    asyncio.run(tool.coroutine("制度.pdf"))

    assert ledger.facts == [RetrievalFact(query="", hits=1, is_document_read=True)]


def _turn(message: str) -> agent.Turn:
    return agent.Turn(
        question=message,
        history=[],
        decision=Decision("kb", "测试", 1.0),
        request=ChatRequest(message=message, web_mode="off"),
        trace=Trace(),
        citations=Citations(),
    )


def test_stream_retries_after_zero_hits(monkeypatch):
    """整条循环里：检索 0 命中后，下一轮模型能看到代码追加的补查提示。"""
    rounds: list[list[dict]] = []

    async def fake_stream(messages, specs, **kwargs):
        rounds.append(list(messages))
        if len(rounds) == 1:
            yield (
                "tool_calls",
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "search_knowledge",
                            "arguments": '{"query": "报销制度"}',
                        },
                    }
                ],
            )
        else:
            yield ("content", "资料里没有这项规定。")

    async def fake_search(query, doc_ids, *, limit, follow_up=False):
        return SearchOutcome([], "没有命中")

    monkeypatch.setattr(agent.providers, "stream_chat_with_tools", fake_stream)
    monkeypatch.setattr(tools, "search_documents", fake_search)
    turn = _turn("报销制度是多少")

    async def drain() -> list[str]:
        return [event.kind async for event in agent.stream(turn)]

    kinds = asyncio.run(drain())

    assert rounds[1][-1]["role"] == "system"
    assert "换实体" in rounds[1][-1]["content"]
    assert any(step.title == "检索充分性" for step in turn.trace.steps)
    assert "trace" in kinds

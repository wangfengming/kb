"""对话编排：规则短路 → LLM 意图 → 预取证据/记忆 → 单次生成 → 落库。

默认单次生成；模型判定需要多份资料或首轮无命中时最多再补查两次。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from kb.chat import agent, db, tools
from kb.chat import intent as intent_service
from kb.chat.tools import Citations
from kb.chat.utils import (
    GREETING,
    SUMMARY_PROMPT,
    ChatEvent,
    ChatRequest,
    Decision,
    Trace,
    elapsed_ms,
    estimate_tokens,
    format_user_context,
    web_allowed,
)
from kb.common.config import settings
from kb.common.service import providers, urltool
from kb.common.service.retrieval import SearchOutcome, embed_query, search_knowledge
from kb.memory import service as memory_service
from kb.memory.service import Memory
from kb.memory.utils import render_for_prompt, should_extract
from kb.memory.utils import summary as memory_summary

log = logging.getLogger(__name__)
MAX_STANDALONE_CHARS = 200

# 后台记忆抽取任务：不留引用的话，任务对象可能被 GC 提前回收
_background: set[asyncio.Task] = set()


async def stream_reply(
    request: ChatRequest,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[ChatEvent]:
    """产出 session → trace → meta → token… → done；断开时不再写助手回答。"""
    started = time.perf_counter()
    conv_id = await db.ensure_conversation(request.conversation_id, request.message)
    yield ChatEvent("session", {"conversation_id": conv_id})

    trace = Trace()
    citations = Citations()
    summary, summary_upto = await db.load_summary_state(conv_id)
    conversation_summary, summary_upto = await _maybe_summarize(conv_id, summary, summary_upto)
    history = await db.load_history(conv_id, after_id=summary_upto)
    user_context = format_user_context(history)

    timings = {"intent_ms": 0, "retrieval_ms": 0, "memory_ms": 0, "llm_ms": 0}

    try:
        decision = _rule_decision(request.message, request.web_mode)
        question = request.message
        outcome = SearchOutcome([], "")
        evidence = ""
        vector: list[float] | None = None
        result = None

        if decision is None:
            intent_step = trace.add("thinking", "判断意图", "正在识别问题类型…")
            # 分类要 1–3 秒，先把这一步推给前端，别让界面只剩一个光标
            yield ChatEvent("trace", trace.payload())
            intent_started = time.perf_counter()
            result, usage = await intent_service.classify_intent(
                request.message, history, conversation_summary
            )
            timings["intent_ms"] = elapsed_ms(intent_started)
            result = result or intent_service.fallback_intent(request.message)
            timings["intent_tokens"] = int(usage.get("total_tokens") or 0)
            timings["intent_cache_hit"] = int(usage.get("prompt_cache_hit_tokens") or 0)
            question = _clean_standalone(
                result.standalone_question, request.message, result.is_question
            )
            if question != request.message:
                trace.add("thinking", "补全追问", f"{request.message} → {question}")
            decision = _decision_from_intent(result, request.web_mode)
            intent_step.detail = (
                f"判为 {decision.intent}（{result.confidence:.2f}）：{decision.reason}"
            )
            intent_step.duration_ms = timings["intent_ms"]
            if decision.intent == "kb":
                search_step = trace.add("thinking", "检索资料", "正在检索知识库…")
                search_started = time.perf_counter()
                vector = await embed_query(question)
                outcome = await search_knowledge(
                    question,
                    request.doc_ids,
                    query_vector=vector,
                    reuse_vector=True,
                    limit=settings.retrieval_context_k,
                )
                timings["retrieval_ms"] = elapsed_ms(search_started)
                search_step.detail = outcome.summary
                search_step.duration_ms = timings["retrieval_ms"]
                decision = _decide(outcome, request.web_mode, decision)
                evidence = tools.format_hits(outcome.hits, citations)

        memories: list[Memory] = []
        memory_snapshot = ""
        memory_update = ""
        if not (decision.intent == "chat" and GREETING.match(request.message)):
            if vector is None:
                vector = await embed_query(question)
            memories = await _recall_memories(trace, vector, timings)
            # 记忆差量属于当前 user 之前；先落库再写 user，保证历史和 prompt 同序
            memory_snapshot, memory_update = await _sync_memory_context(conv_id, memories)

        user_message_id: int | None = None
        if not request.regenerate:
            user_message_id = await db.add_user_message(conv_id, request.message, None)
        if question != request.message:
            await _set_rewritten(user_message_id, question)
        memory_task = None
        if not request.regenerate and _memory_candidate(decision, result, request.message):
            memory_task = _start_memory(conv_id, request.message, user_context)
        # 重新生成会覆盖上一条回答；只有本次生成成功时才丢弃旧的
        superseded = await db.last_assistant_id(conv_id) if request.regenerate else None
        yield ChatEvent("trace", trace.payload())
        yield ChatEvent("meta", _meta_payload(decision, citations))

        turn = agent.Turn(
            question=question,
            history=history,
            decision=decision,
            request=request,
            trace=trace,
            citations=citations,
            evidence=evidence,
            allow_tools=_allow_tools(decision, outcome.hits, result),
            history_tokens=_history_token_budget(conversation_summary),
            conversation_summary=conversation_summary,
            memory_snapshot=memory_snapshot,
            memory_update=memory_update,
        )
        async for event in agent.stream(turn, is_disconnected):
            yield event
        if turn.reply.stopped:
            return

        timings["llm_ms"] = turn.llm_ms
        trace.add("thinking", "生成回答", None, turn.llm_ms)

        # 工具结果在生成过程中才确定，收尾时再补一次 meta，前端引用面板才是全的
        yield ChatEvent("meta", _meta_payload(decision, citations))
        content = "".join(turn.reply.parts)
        _settle_memory(memory_task, trace)
        await _persist(conv_id, decision, citations, content, trace, started, timings, turn.usage)
        if superseded is not None:
            await db.delete_message(superseded)
        yield ChatEvent("trace", trace.payload())
        yield ChatEvent("done", {"conversation_id": conv_id, "content": content})
    except providers.ProviderError as exc:
        yield ChatEvent("error", {"message": str(exc)})


def _rule_decision(message: str, web_mode: str) -> Decision | None:
    """只做 0 成本短路；其余交给检索结果决定。"""
    if GREETING.match(message):
        return Decision("chat", "寒暄/致谢", 1.0)
    if urltool.extract_url(message):
        return Decision("web", "消息里给了链接", 1.0)
    if web_mode != "force":
        return None
    if web_allowed(web_mode):
        return Decision("web", "用户要求强制联网", 1.0)
    return Decision("chat", "未开启联网能力", 1.0)


async def _set_rewritten(message_id: int | None, question: str) -> None:
    """补记检索用的独立问题；调试字段写失败不影响回答。"""
    if message_id is None:
        return
    try:
        await db.set_rewritten_query(message_id, question)
    except Exception as exc:  # noqa: BLE001 - 调试字段，不能阻断主流程
        log.warning("独立问题落库失败：%s", exc)


def _decision_from_intent(result: intent_service.IntentResult, web_mode: str) -> Decision:
    """把结构化意图映射成路由；联网关闭时 web 回退 kb。"""
    reason = result.reason[:200]
    if result.intent == "web" and not web_allowed(web_mode):
        return Decision("kb", f"{reason}；联网未开启，改为知识库", result.confidence)
    return Decision(result.intent, reason, result.confidence)


def _clean_standalone(raw: str, original: str, is_question: bool) -> str:
    """只接受语义模型确认的追问补全；陈述句或过长内容退回原句。"""
    text = raw.strip().strip('"“”「」').strip()
    if not is_question or not text or len(text) > MAX_STANDALONE_CHARS:
        return original
    return text


def _decide(outcome: SearchOutcome, web_mode: str, prior: Decision | None = None) -> Decision:
    """检索结果决定默认路由；没命中时把联网工具留给模型自己判断。"""
    if outcome.hits:
        confidence = max(prior.confidence, 0.7) if prior else 0.7
        return Decision("kb", f"检索命中 {len(outcome.hits)} 段", confidence)
    if web_allowed(web_mode):
        confidence = prior.confidence if prior else 0.4
        return Decision("kb", "知识库未命中，可按需联网", confidence)
    confidence = prior.confidence if prior else 0.4
    return Decision("chat", "知识库未命中，直接回答", confidence)


def _allow_tools(
    decision: Decision, hits: list, result: intent_service.IntentResult | None
) -> bool:
    """预取足够时只生成一次；需要多份资料或首轮无命中才允许补查。"""
    if decision.intent == "web":
        return True
    if not hits:
        return True
    return bool(result and result.multi_hop)


def _history_token_budget(summary: str) -> int:
    """历史预算只随摘要变化：证据多少不再移动历史窗口，前缀缓存才稳定。"""
    budget = settings.context_high_watermark_tokens - estimate_tokens(summary) - 500
    return max(800, budget)


async def _recall_memories(
    trace: Trace, vector: list[float] | None, timings: dict[str, int]
) -> list[Memory]:
    """召回长期记忆；失败只降级这一层，不阻断回答。"""
    if not settings.memory_enabled:
        return []
    started = time.perf_counter()
    try:
        items = await memory_service.recall_with_vector(vector)
        detail = memory_summary(items)
    except Exception as exc:  # noqa: BLE001 - 记忆是增强项，任何失败都不能影响回答
        log.warning("长期记忆召回失败：%s", exc)
        items, detail = [], "召回失败，本轮不使用记忆"
    timings["memory_ms"] = elapsed_ms(started)
    trace.add("thinking", "回忆长期记忆", detail, timings["memory_ms"])
    return items


async def _maybe_summarize(conv_id: str, summary: str, upto: int) -> tuple[str, int]:
    """未摘要历史达到 token 高水位时生成滚动摘要；失败保留旧摘要。"""
    rows = await db.load_messages_for_summary(
        conv_id, upto, settings.summary_raw_tail_turns * 2, 100
    )
    if not rows:
        return summary, upto
    source = rows[: settings.summary_source_messages]
    projected = estimate_tokens(summary) + sum(estimate_tokens(str(row["content"])) for row in rows)
    turns = sum(1 for row in rows if row["role"] == "user")
    if projected < settings.context_hard_ceiling_tokens and turns < settings.summary_min_new_turns:
        return summary, upto
    # 只按 token 触发：短对话攒满消息条数也不值得多花一次摘要调用
    if projected < settings.context_high_watermark_tokens:
        return summary, upto
    text = await _summarize(summary, source)
    if not text:
        return summary, upto
    next_upto = int(source[-1]["id"])
    try:
        await db.save_summary_state(conv_id, text, next_upto)
    except Exception as exc:  # noqa: BLE001 - 摘要失败不影响本轮回答
        log.warning("会话摘要落库失败：%s", exc)
        return summary, upto
    return text, next_upto


async def _summarize(summary: str, rows: list) -> str:
    """调用小模型压缩旧消息；失败时用有界本地摘要兜底。"""
    lines = [
        f"{'用户' if row['role'] == 'user' else '助手'}：{str(row['content'])[:600]}"
        for row in rows
    ]
    prompt = SUMMARY_PROMPT.format(
        max_chars=settings.summary_max_chars,
        summary=summary or "（无）",
        messages="\n".join(lines),
    )
    try:
        text = await providers.complete_text(
            prompt,
            settings.llm_classifier_model,
            max_tokens=min(settings.context_target_tokens, 1200),
        )
        text = text.strip()[: settings.summary_max_chars]
        if text:
            return text
    except Exception as exc:  # noqa: BLE001 - 摘要失败不能阻断回答
        log.warning("会话摘要模型不可用：%s", exc)
    return _local_summary(summary, rows)


def _local_summary(summary: str, rows: list) -> str:
    """模型不可用时的本地兜底：保留旧摘要和最近用户原话。"""
    items = [summary] if summary else []
    for row in rows:
        if row["role"] != "user":
            continue
        text = str(row["content"]).strip()[:160]
        if text:
            items.append(f"用户曾{text}")
    return "\n".join(items)[-settings.summary_max_chars :]


async def _sync_memory_context(conv_id: str, memories: list[Memory]) -> tuple[str, str]:
    """固定初始记忆快照，后续变化追加为 system 更新，避免改写历史前缀。"""
    if not settings.memory_enabled:
        return "", ""
    try:
        snapshot, seen = await db.load_memory_state(conv_id)
        current = await memory_service.all_map()
        if snapshot is None:
            snapshot = {item.id: _memory_payload(item) for item in memories}
            seen = dict(snapshot)
            await db.save_memory_state(conv_id, snapshot, seen)
            return _snapshot_text(snapshot), ""

        seen = seen or {}
        recalled_ids = {item.id for item in memories}
        changes: list[str] = []
        for memory_id, old in seen.items():
            now = current.get(memory_id)
            if now is None:
                changes.append(f"- [删除] {old.get('content', '')}")
            elif now.content != old.get("content"):
                changes.append(f"- [更新] {now.content}（覆盖旧内容：{old.get('content', '')}）")
        for memory_id, item in current.items():
            if memory_id not in seen and memory_id in recalled_ids:
                changes.append(f"- [新增] {item.content}")
        if not changes:
            return _snapshot_text(snapshot), ""

        next_seen: dict = {}
        for memory_id in seen:
            now = current.get(memory_id)
            if now is not None:
                next_seen[memory_id] = _memory_payload(now)
        for memory_id in recalled_ids:
            now = current.get(memory_id)
            if now is not None:
                next_seen[memory_id] = _memory_payload(now)
        update = "## 长期记忆更新（后出现的覆盖同一条）\n" + "\n".join(changes)
        update = update[: settings.summary_max_chars]
        # 消息与 seen 同事务提交：消息写失败时不能推进 seen，否则这条差量永久丢失
        await db.add_memory_update(conv_id, update, snapshot, next_seen)
        return _snapshot_text(snapshot), update
    except Exception as exc:  # noqa: BLE001 - 记忆是增强项，失败不阻断主流程
        log.warning("会话记忆状态同步失败：%s", exc)
        return "", ""


def _memory_payload(memory: Memory) -> dict:
    return {"kind": memory.kind, "content": memory.content}


def _snapshot_text(snapshot: dict) -> str:
    items = [
        Memory(str(memory_id), str(value.get("kind") or ""), str(value.get("content") or ""))
        for memory_id, value in snapshot.items()
    ]
    return render_for_prompt(items)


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


def _start_memory(
    conv_id: str, message: str, context: str
) -> asyncio.Task[tuple[int, int]] | None:
    """抽取与回答并发跑：不占回答时延，又能在收尾时把结果写进轨迹。"""
    if not settings.memory_enabled:
        return None
    task = asyncio.create_task(memory_service.remember_turn(message, conv_id, context))
    _background.add(task)
    task.add_done_callback(_remember_done)
    return task


def _settle_memory(task: asyncio.Task[tuple[int, int]] | None, trace: Trace) -> None:
    """回答收尾时把抽取结果写进轨迹；没跑完就如实说在后台继续。"""
    if task is None:
        return
    if not task.done():
        trace.add("thinking", "长期记忆", "后台整理中，完成后可在记忆页查看")
        return
    if task.cancelled():
        trace.add("thinking", "长期记忆", "整理已取消")
        return
    try:
        added, updated = task.result()
    except Exception:  # noqa: BLE001 - 具体异常已由完成回调记录
        trace.add("thinking", "长期记忆", "整理失败，本轮不记录")
        return
    detail = f"新增 {added} 条，更新 {updated} 条" if added or updated else "没有值得长期保留的信息"
    trace.add("thinking", "长期记忆", detail)


def _remember_done(task: asyncio.Task) -> None:
    _background.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.warning("长期记忆抽取失败：%s", error)


async def _persist(
    conv_id: str,
    decision: Decision,
    citations: Citations,
    content: str,
    trace: Trace,
    started: float,
    timings: dict[str, int],
    usage: dict,
) -> None:
    """写助手消息；把真实墙钟、阶段耗时和模型 usage 一并落库。"""
    await db.add_assistant_message(
        conv_id,
        content,
        decision.intent,
        {
            "confidence": decision.confidence,
            "reason": decision.reason,
            "sources": _sources_payload(citations),
            "trace": trace.payload(),
            "latency_ms": {
                "total_ms": elapsed_ms(started),
                "intent_ms": timings.get("intent_ms", 0),
                "intent_tokens": timings.get("intent_tokens", 0),
                "intent_cache_hit": timings.get("intent_cache_hit", 0),
                "retrieval_ms": timings.get("retrieval_ms", 0),
                "memory_ms": timings.get("memory_ms", 0),
                "llm_ms": timings.get("llm_ms", 0),
                "usage": usage,
            },
        },
    )


def _sources_payload(citations: Citations) -> list[dict]:
    """补上 1 起的编号：模型用 [n]，前端按同一套编号展示。"""
    return [{"index": index, **item} for index, item in enumerate(citations.items, start=1)]


def _meta_payload(decision: Decision, citations: Citations) -> dict:
    return {
        "route": decision.intent,
        "reason": decision.reason,
        "confidence": round(decision.confidence, 3),
        "probe_top1": None,
        "degraded": decision.degraded,
        "sources": _sources_payload(citations),
    }

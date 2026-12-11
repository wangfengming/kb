"""对话编排：规则短路 → LLM 意图 → 预取证据/记忆 → 单次生成 → 落库。

默认单次生成；模型判定需要多份资料或首轮无命中时最多再补查两次。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator

from kb import observability, providers
from kb.chat import agent, conversations, conversations_db, db, tools, urltool
from kb.chat import context as context_service
from kb.chat import intent as intent_service
from kb.chat import usage as usage_service
from kb.chat.persist import persist_stopped, persist_turn
from kb.chat.tools import Citations
from kb.chat.utils import (
    GREETING,
    ChatEvent,
    ChatRequest,
    Decision,
    Trace,
    elapsed_ms,
    format_user_context,
    web_allowed,
)
from kb.common.config import settings
from kb.memory import service as memory_service
from kb.memory.service import Memory
from kb.memory.utils import render_for_prompt, should_extract
from kb.memory.utils import summary as memory_summary
from kb.retrieval.retrieval import SearchOutcome, embed_query, search_knowledge

log = logging.getLogger(__name__)
MAX_STANDALONE_CHARS = 200

# 后台记忆抽取任务：不留引用的话，任务对象可能被 GC 提前回收
_background: set[asyncio.Task] = set()


async def stream_reply(request: ChatRequest) -> AsyncIterator[ChatEvent]:
    """产出 session → trace → meta → user → token… → done；起名迟到时再补一次 title。

    客户端断开由 StreamingResponse 取消协程：已流出去的半截回答补写为 stopped 消息，
    提问保留，可以重新回答或编辑重发。
    """
    started = time.perf_counter()
    editing = request.edit_message_id
    created = False
    if editing is not None:
        conv_id = request.conversation_id
        assert conv_id is not None
    else:
        conv_id, created = await conversations.ensure_conversation(
            request.conversation_id, request.message
        )
    yield ChatEvent("session", {"conversation_id": conv_id})
    # 首问起名与回答并发；赶得上就在 done 前推一次，赶不上补推
    title_task = conversations.start_title_generation(conv_id, request.message) if created else None

    # 编辑在同一事务里删旧轮次、写新提问：取消不会留下被删掉的旧轮次；
    # 普通提问等意图与记忆就绪后再落库，中途取消就不写这条提问。
    user_message_id: int | None = None
    if editing is not None:
        user_message_id = await db.replace_turn(conv_id, editing, request.message)
        yield ChatEvent("user", {"message_id": user_message_id})

    trace = Trace()
    citations = Citations()
    greeting = bool(GREETING.match(request.message))
    summary, summary_upto, memory_ids = await conversations_db.load_context_state(conv_id)
    # 记忆只存 id、值每轮现读；问候轮不召回记忆，也就不必读库。
    # 这里先按上一轮结束时的集合估一次上下文占用，给下面的压缩判断用。
    memory_map = await _memory_map() if not greeting else {}
    memory_text = _memory_block(memory_ids, memory_map or {})
    conversation_summary, summary_upto = await context_service.maybe_summarize(
        conv_id, summary, summary_upto, memory_text
    )
    history = await db.load_history(conv_id, after_id=summary_upto, before_id=user_message_id)
    user_context = format_user_context(history)

    timings = {"intent_ms": 0, "retrieval_ms": 0, "memory_ms": 0, "llm_ms": 0}
    # 整轮请求挂在一个根 span 下：检索、工具、模型调用都会自动嵌套
    span = observability.open_span(
        "chat.turn",
        session_id=conv_id,
        tags=["chat", request.web_mode],
        trace_name=" ".join(request.message.split())[:80],
        metadata={
            "regenerate": request.regenerate,
            "edit": getattr(request, "edit_message_id", None) is not None,
        },
        input={"message": request.message, "doc_ids": request.doc_ids},
    )

    try:
        decision = _rule_decision(request.message, request.web_mode)
        question = request.message
        outcome = SearchOutcome([], "")
        evidence = ""
        vector: list[float] | None = None
        result = None
        intent_usage: dict = {}

        if decision is None:
            intent_step = trace.add("thinking", "判断意图", "正在识别问题类型…")
            # 分类要 1–3 秒，先把这一步推给前端，别让界面只剩一个光标
            yield ChatEvent("trace", trace.payload())
            intent_started = time.perf_counter()
            result, usage = await intent_service.classify_intent(
                request.message, history, conversation_summary
            )
            intent_usage = usage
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

        # 先把默认路由记到根 span：即使后面生成失败，也能按 route 找到这一轮
        span.update(metadata=_span_metadata(request, decision.intent))

        memories: list[Memory] = []
        memory_block = ""
        if not (decision.intent == "chat" and greeting):
            if vector is None:
                vector = await embed_query(question)
            memories = await _recall_memories(trace, vector, timings)
            # 会话只记记忆 id，值现读现渲染；不进 messages，也不动历史顺序
            memory_block = await _sync_memory_context(conv_id, memories, memory_ids, memory_map)

        if not request.regenerate and user_message_id is None:
            user_message_id = await db.add_user_message(conv_id, request.message, None)
            # 前端把这条提问的本地 id 换成库里的 id，编辑重发才有稳定标识
            yield ChatEvent("user", {"message_id": user_message_id})
        if question != request.message:
            await _set_rewritten(user_message_id, question)
        memory_task = None
        if not request.regenerate and _memory_candidate(decision, result, request.message):
            memory_task = _start_memory(conv_id, request.message, user_context)
        # 重新生成只替换最后一条提问之后的回答；本次生成成功才丢弃旧的
        superseded = await db.last_answer_id(conv_id) if request.regenerate else None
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
            history_tokens=context_service.history_token_budget(conversation_summary),
            conversation_summary=conversation_summary,
            memory_block=memory_block,
        )
        # 进入落库之后不再补写「已停止」：取消刚好落在写入中间时，宁可少一条也不能写重
        settled = False
        try:
            async for event in agent.stream(turn):
                yield event
            timings["llm_ms"] = turn.llm_ms
            trace.add("thinking", "生成回答", None, turn.llm_ms)

            # 工具结果在生成过程中才确定，收尾时再补一次 meta，前端引用面板才是全的
            yield ChatEvent("meta", _meta_payload(decision, citations))
            content = "".join(turn.reply.parts)
            _settle_memory(memory_task, trace)
            turn_usage = usage_service.merge_usage(intent_usage, turn.usage)
            settled = True
            span.update(
                metadata=_span_metadata(request, decision.intent),
                output={"answer": content[:2000]},
            )
            await persist_turn(
                conv_id, decision, citations, content, trace, started, timings, turn_usage
            )
            if superseded is not None:
                await db.delete_message(superseded)
            yield ChatEvent("trace", trace.payload())
            # 用量是增强信息：读失败不能把已经生成的回答变成一次错误
            try:
                snapshot = await usage_service.snapshot(conv_id)
                if snapshot is not None:
                    yield ChatEvent("usage", snapshot)
            except Exception as exc:  # noqa: BLE001 - 记账失败不影响本轮回答
                log.warning("会话用量读取失败：%s", exc)
            generated_title = _finished_title(title_task) if title_task is not None else None
            if generated_title:
                yield ChatEvent("title", {"conversation_id": conv_id, "title": generated_title})
            yield ChatEvent("done", {"conversation_id": conv_id, "content": content})
            # done 之后最多再等一小段：起名比回答慢时补推一次，侧栏不必等用户刷新
            if title_task is not None and not generated_title:
                late_title = await _late_title(title_task)
                if late_title:
                    yield ChatEvent("title", {"conversation_id": conv_id, "title": late_title})
        except asyncio.CancelledError:
            # 客户端断开：已流出去的内容不能白丢。这里不能 await——所在取消域会立刻再抛，
            # 写库交给独立任务；一个字都没流出去就不写，留提问让用户重试。
            if not settled:
                persist_stopped(
                    conv_id, decision, citations, turn, trace, started, timings, intent_usage
                )
            raise
    except providers.ProviderError as exc:
        span.update(level="ERROR", status_message=str(exc))
        yield ChatEvent("error", {"message": str(exc)})
    finally:
        span.close()


def _finished_title(task: asyncio.Task[str | None]) -> str | None:
    """done 之前只读已完成的任务；没赶上的交给 `_late_title` 补推。"""
    if not task.done() or task.cancelled():
        return None
    if task.exception() is not None:
        return None
    return task.result()


async def _late_title(task: asyncio.Task[str | None]) -> str | None:
    """done 之后再等一小段，把迟到的起名结果补推给前端；超时就留给列表刷新。

    shield 包住任务：客户端在等待期间断开，标题仍然会落库。
    """
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=settings.title_late_wait_s)
    except TimeoutError:
        return None
    except Exception:  # noqa: BLE001 - 任务异常已由 done callback 记日志
        return None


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


def _span_metadata(request: ChatRequest, route: str) -> dict:
    """根 span 的稳定元数据；工具把意图改成 web 后，收尾时用最终值再更新一次。"""
    return {
        "regenerate": request.regenerate,
        "edit": getattr(request, "edit_message_id", None) is not None,
        "route": route,
    }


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


async def _memory_map() -> dict[str, Memory] | None:
    """当前记忆库；读不到返回 None，本轮按“没有记忆”降级，也不动已记录的 id。"""
    if not settings.memory_enabled:
        return {}
    try:
        return await memory_service.all_map()
    except Exception as exc:  # noqa: BLE001 - 记忆是增强项，失败不阻断回答
        log.warning("记忆库读取失败：%s", exc)
        return None


async def _sync_memory_context(
    conv_id: str,
    memories: list[Memory],
    memory_ids: list[str],
    memory_map: dict[str, Memory] | None,
) -> str:
    """把本轮召回的记忆并进会话，返回渲染好的记忆块。

    会话只记 id、值每轮现读：模型看到的永远是当前真值，删除的记忆自然消失，
    不需要"快照旧值 + 补丁纠正"这套让模型自己仲裁的状态。
    """
    if not settings.memory_enabled:
        return ""
    if memory_map is None:
        # 这一轮读不到记忆库：不带记忆，也不清理已记录的 id（否则一次抖动就把列表清空）
        return ""
    alive = set(memory_map)
    recalled = [item.id for item in memories]
    # 有新增，或者记忆库里已经删掉了某个 id，才需要动库
    if not recalled and all(memory_id in alive for memory_id in memory_ids):
        return _memory_block(memory_ids, memory_map)
    try:
        merged = await conversations_db.add_memory_ids(conv_id, recalled, alive)
    except Exception as exc:  # noqa: BLE001 - 记忆是增强项，失败不阻断主流程
        log.warning("会话记忆 id 落库失败：%s", exc)
        merged = sorted((set(memory_ids) & alive) | set(recalled))
    return _memory_block(merged, memory_map)


def _memory_block(memory_ids: list[str], memory_map: dict[str, Memory]) -> str:
    """把会话接触过的记忆按当前值渲染成 system 背景；库里已删除的 id 自动跳过。"""
    return render_for_prompt(
        [memory_map[memory_id] for memory_id in memory_ids if memory_id in memory_map]
    )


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


def _start_memory(conv_id: str, message: str, context: str) -> asyncio.Task[tuple[int, int]] | None:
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


def _meta_payload(decision: Decision, citations: Citations) -> dict:
    return {
        "route": decision.intent,
        "reason": decision.reason,
        "confidence": round(decision.confidence, 3),
        "probe_top1": None,
        "degraded": decision.degraded,
        "sources": citations.payload(),
    }

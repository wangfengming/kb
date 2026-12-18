package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.chat.ChatUsage.Tokens;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;

final class ChatTurn {
    final UUID id;
    final ChatInput input;
    final boolean evaluation;
    final ChatSse.Trace trace = new ChatSse.Trace();
    final List<Map<String, Object>> sources = new ArrayList<>();
    final StringBuilder text = new StringBuilder();
    private final long start = System.nanoTime();
    ChatIntent.Decision decision;
    String route;
    ChatContext.Snapshot context;
    java.util.concurrent.CompletableFuture<String> memoryTask;
    Tokens usage = Tokens.EMPTY;
    int intentMs;
    int llmMs;
    int memoryMs;
    int retrievalMs;
    boolean settled;

    ChatTurn(UUID id, ChatInput input) {
        this(id, input, false);
    }

    ChatTurn(UUID id, ChatInput input, boolean evaluation) {
        this.id = id;
        this.input = input;
        this.evaluation = evaluation;
    }

    void choose(ChatIntent.Decision decision) {
        this.decision = decision;
        route = decision.route();
        usage = usage.plus(decision.usage());
    }

    Map<String, Object> meta() {
        return Payload.of("route", route, "reason", decision.reason(), "confidence", decision.confidence(),
            "probe_top1", null, "sources", sources);
    }

    MessageRepository.StoredReply reply(boolean stopped) {
        trace.settle();
        var timing = Map.<String, Object>of("total_ms", elapsed(start), "intent_ms", intentMs,
            "intent_tokens", decision.usage().input() + decision.usage().output(),
            "intent_cache_hit", decision.usage().hit(), "retrieval_ms", retrievalMs,
            "memory_ms", memoryMs, "llm_ms", llmMs);
        return new MessageRepository.StoredReply(id, text.toString(), route, decision.reason(), decision.confidence(),
            sources, trace.payload(), timing, usage, stopped);
    }

    int elapsed() { return elapsed(start); }

    static int elapsed(long started) {
        return (int) ((System.nanoTime() - started) / 1_000_000);
    }
}

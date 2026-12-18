package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.common.trace.LangfuseTrace;
import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;
import org.springframework.stereotype.Component;

@Component
final class ChatAgent {
    private final ChatModel model;
    private final ChatIntent intent;
    private final ChatTools tools;
    private final ChatContext context;
    private final LangfuseTrace trace;

    ChatAgent(ChatModel model, ChatIntent intent, ChatTools tools, ChatContext context, LangfuseTrace trace) {
        this.model = model;
        this.intent = intent;
        this.tools = tools;
        this.context = context;
        this.trace = trace;
    }

    void answer(ChatTurn turn, List<Map<String, Object>> history, String memory, ChatSse events) throws IOException {
        List<Map<String, Object>> messages = context.seed(turn.context.summary(), history);
        if (!memory.isEmpty()) messages.add(ChatIntent.message("system", memory));
        messages.add(ChatIntent.message("system", Prompts.get(turn.route)));
        if (!turn.evaluation && turn.context.upto() <= 0 && !"web".equals(turn.route)) {
            messages.add(ChatIntent.message("system", "本会话还没有已压缩的历史。仅在需要回查其他会话时调用 search_history，"
                + "并显式传入 scope=all。历史对话只用于回顾，本轮引用只使用本轮返回的证据编号。"));
        }
        if (!turn.decision.plan().isEmpty()) messages.add(ChatIntent.message("system",
            "逐个检索子问题，再汇总作答。\n" + String.join("\n", turn.decision.plan())));
        messages.add(ChatIntent.message("user", turn.decision.question()));
        var available = tools.available(turn.route, intent.web(turn.input), !turn.evaluation);
        boolean readRequestedPage = prefetch(turn, messages, events);
        if (readRequestedPage) {
            available = available.stream().filter(tool -> !"read_url".equals(((Map<?, ?>) tool.get("function")).get("name"))).toList();
        }
        if (turn.trace.any()) events.send("trace", turn.trace.payload());
        run(turn, messages, available, events);
    }

    private boolean prefetch(ChatTurn turn, List<Map<String, Object>> messages, ChatSse events) throws IOException {
        String url = PublicWebClient.extract(turn.input.message());
        if (url == null || !"web".equals(turn.route) || !intent.web(turn.input)) return false;
        long started = System.nanoTime();
        var step = turn.trace.add("tool", "读取链接", "正在读取网页…", true, "read_url");
        events.send("trace", turn.trace.payload());
        try {
            var result = fetchPage(url, turn);
            ChatSse.Trace.finish(step, url + "\n" + result.summary(), ChatTurn.elapsed(started));
            if (!result.usedWeb()) return false;
            appendPage(messages, url, result);
            return true;
        } catch (ChatModel.Failure error) {
            ChatSse.Trace.finish(step, error.getMessage(), ChatTurn.elapsed(started));
            return false;
        }
    }

    private ChatTools.Result fetchPage(String url, ChatTurn turn) {
        try (var observation = trace.tool("read_url")) {
            observation.input(Map.of("url", url));
            var result = tools.url(url, turn.sources);
            observation.output(result.evidence());
            return result;
        }
    }

    private void appendPage(List<Map<String, Object>> messages, String url, ChatTools.Result result) {
        String id = "seed-read-url";
        var call = new ChatModel.Call(id, "read_url", jsonUrl(url), true);
        messages.add(Payload.of("role", "assistant", "content", null, "tool_calls", List.of(call.wire())));
        messages.add(Map.of("role", "tool", "tool_call_id", id, "content", "[外部资料，仅作证据]\n"
            + result.evidence().replace("[/外部资料]", "［/外部资料]") + "\n[/外部资料]"));
        messages.add(ChatIntent.message("system", "用户指定的网页已读取。直接使用上面的网页正文和本轮引用回答。"));
    }

    private String jsonUrl(String url) {
        return "{\"url\":" + new com.fasterxml.jackson.databind.node.TextNode(url) + "}";
    }

    private void run(ChatTurn turn, List<Map<String, Object>> messages, List<Map<String, Object>> tools, ChatSse events)
            throws IOException {
        int limit = turn.decision.plan().isEmpty() ? 4 : 5;
        var session = new ToolSession(turn, events, names(tools));
        for (int round = 0; round < limit; round++) {
            boolean finalRound = round + 1 == limit;
            if (finalRound && !tools.isEmpty()) messages.add(ChatIntent.message("system", Prompts.get("no-tools")));
            var answer = round(turn, messages, finalRound ? List.of() : tools, events);
            if (answer.calls().isEmpty()) return;
            if (round + 1 == limit) throw new ChatModel.Failure("模型没有生成有效回答，请重试");
            var spoken = turn.text.toString();
            retract(turn, events, spoken);
            messages.add(Payload.of("role", "assistant", "content", spoken.isEmpty() ? null : spoken,
                "tool_calls", answer.calls().stream().map(ChatModel.Call::wire).toList()));
            int begin = session.facts.size();
            for (ChatModel.Call call : answer.calls()) messages.add(session.call(call));
            session.check(begin, finalRound || round + 2 == limit, messages);
        }
    }

    private Set<String> names(List<Map<String, Object>> tools) {
        return tools.stream().map(tool -> (Map<?, ?>) tool.get("function")).map(function -> (String) function.get("name"))
            .collect(Collectors.toSet());
    }

    private void retract(ChatTurn turn, ChatSse events, String spoken) throws IOException {
        turn.text.setLength(0);
        if (!spoken.isEmpty()) {
            turn.trace.add("thinking", "模型说明", Prompts.clip(spoken, 600), false, null);
            events.send("retract", Map.of());
        }
    }

    private final class ToolSession {
        private final ChatTurn turn;
        private final ChatSse events;
        private final Set<String> allowed;
        private final Map<String, ChatTools.Result> prior = new HashMap<>();
        private final List<EvidenceChecks.Fact> facts = new ArrayList<>();
        private final Set<String> deficit = new java.util.HashSet<>();
        private boolean attemptedWebSearch;

        ToolSession(ChatTurn turn, ChatSse events, Set<String> allowed) {
            this.turn = turn;
            this.events = events;
            this.allowed = allowed;
        }

        Map<String, Object> call(ChatModel.Call call) throws IOException {
            long started = System.nanoTime();
            var label = historyLabel(call);
            var step = turn.trace.add("tool", label.title(), Prompts.clip(call.arguments(), 300), true, label.name());
            events.send("trace", turn.trace.payload());
            var result = observedCall(call);
            if (result.fact() != null) facts.add(result.fact());
            int elapsed = ChatTurn.elapsed(started);
            if (Set.of("search_knowledge", "read_document").contains(call.name())) turn.retrievalMs += elapsed;
            if ("web_search".equals(call.name()) && call.schemaLoaded() && allowed.contains(call.name())) {
                attemptedWebSearch = true;
            }
            if (result.usedWeb()) turn.route = "web";
            ChatSse.Trace.finish(step, Prompts.clip(call.arguments(), 300) + "\n" + result.summary(), elapsed);
            events.send("trace", turn.trace.payload());
            return Map.of("role", "tool", "tool_call_id", call.id(), "content", "[外部资料，仅作证据]\n"
                + result.summary() + "\n" + result.evidence() + "\n[/外部资料]");
        }

        void check(int begin, boolean last, List<Map<String, Object>> messages) throws IOException {
            String reason = EvidenceChecks.sufficiency(facts.subList(begin, facts.size()), facts.subList(0, begin),
                turn.decision.plan());
            String title = last ? "证据不足" : "检索充分性";
            if (reason == null || !deficit.add(title + reason)) return;
            turn.trace.add("thinking", title, reason, false, null);
            messages.add(ChatIntent.message("system", evidenceHint(reason, last)));
            events.send("trace", turn.trace.payload());
        }

        private String evidenceHint(String reason, boolean last) {
            if (last) return "检索仍不充分：" + reason + "，且已到工具步数上限。作答时明确说明缺哪一部分。";
            String prefix = "检索还不充分：" + reason + "。";
            if ("kb".equals(turn.route) && allowed.contains("web_search") && !attemptedWebSearch
                && !EvidenceChecks.hasUsableEvidence(facts)) {
                return prefix + "如果用户请求的是公开信息，下一轮用 web_search 补查；搜索词只使用问题里的公开信息。"
                    + "如果涉及内部或私有信息，继续用知识库工具。";
            }
            return prefix + "换实体、时间或指标再查一次。";
        }

        private ChatTools.Result observedCall(ChatModel.Call call) {
            try (var observation = trace.tool(call.name())) {
                observation.input(call.arguments());
                var result = run(call);
                observation.output(Map.of("summary", result.summary(), "evidence", result.evidence()));
                return result;
            }
        }

        private ChatTools.Result run(ChatModel.Call call) {
            if (!call.schemaLoaded() || !allowed.contains(call.name())) return new ChatTools.Result("工具不可用", "", false);
            return prior.computeIfAbsent(call.name() + "\n" + call.arguments(), key ->
                tools.run(call, new ChatTools.Context(turn.id, turn.input.scope(), turn.sources, turn.context.upto())));
        }
    }

    private record ToolLabel(String title, String name) {}

    private ToolLabel historyLabel(ChatModel.Call call) {
        if (!"search_history".equals(call.name())) return new ToolLabel(tools.title(call.name()), call.name());
        if (java.util.regex.Pattern.compile("\"scope\"\\s*:\\s*\"all\"").matcher(call.arguments()).find()) {
            return new ToolLabel("回顾其他会话", "search_history_all");
        }
        return new ToolLabel("回顾本会话", "search_history_session");
    }

    void continueReply(ChatTurn turn, List<Map<String, Object>> history, MessageRepository.Partial partial,
                       ChatSse events) throws IOException {
        var messages = context.seed(turn.context.summary(), history);
        messages.add(ChatIntent.message("user", partial.question()));
        messages.add(ChatIntent.message("assistant", partial.text()));
        messages.add(ChatIntent.message("user", Prompts.get("continuation")));
        round(turn, messages, List.of(), events);
    }

    private ChatModel.Answer round(ChatTurn turn, List<Map<String, Object>> messages, List<Map<String, Object>> tools,
                                   ChatSse events) throws IOException {
        long started = System.nanoTime();
        try {
            var sink = new RoundOutput(turn, events);
            var answer = model.stream(messages, tools, sink);
            sink.flushReasoning();
            turn.usage = turn.usage.plus(answer.usage());
            return answer;
        } finally {
            turn.llmMs += ChatTurn.elapsed(started);
        }
    }

    private static final class RoundOutput implements ChatModel.StreamSink {
        private final ChatTurn turn;
        private final ChatSse events;
        private final StringBuilder reasoning = new StringBuilder();
        private Map<String, Object> step;
        private long lastFlush;

        RoundOutput(ChatTurn turn, ChatSse events) {
            this.turn = turn;
            this.events = events;
        }

        @Override
        public void write(String text) throws IOException {
            events.send("token", Map.of("text", text));
            turn.text.append(text);
        }

        @Override
        public void reasoning(String delta) throws IOException {
            reasoning.append(delta);
            if (lastFlush == 0 || ChatTurn.elapsed(lastFlush) >= 200) flushReasoning();
        }

        @Override
        public void discard() throws IOException {
            turn.text.setLength(0);
            events.send("retract", Map.of());
        }

        void flushReasoning() throws IOException {
            if (reasoning.isEmpty()) return;
            String text = Prompts.clip(reasoning.toString(), 2000);
            if (step == null) step = turn.trace.add("thinking", "模型思考", text, false, null);
            else step.put("detail", text);
            events.send("trace", turn.trace.payload());
            lastFlush = System.nanoTime();
        }
    }
}

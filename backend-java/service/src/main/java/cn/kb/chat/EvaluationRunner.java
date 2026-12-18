package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.common.SearchSettings;
import cn.kb.common.Settings;
import cn.kb.retrieval.RetrievalService;
import cn.kb.documents.DocumentRepository;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.CommandLineRunner;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

@Component
@Profile("eval")
final class EvaluationRunner implements CommandLineRunner {
    private final ObjectMapper json;
    private final ChatIntent intent;
    private final ChatModel model;
    private final ChatService chat;
    private final ChatTools tools;
    private final RetrievalService retrieval;
    private final SearchSettings settings;
    private final DocumentRepository documents;
    private final boolean realModel;
    private final Path requestPath;
    private final Path resultPath;

    EvaluationRunner(ObjectMapper json, ChatIntent intent, ChatModel model, ChatService chat, ChatTools tools,
                     RetrievalService retrieval, SearchSettings settings, Settings modelSettings, DocumentRepository documents,
                     @Value("${kb.eval.request}") Path requestPath, @Value("${kb.eval.result}") Path resultPath) {
        this.json = json;
        this.intent = intent;
        this.model = model;
        this.chat = chat;
        this.tools = tools;
        this.retrieval = retrieval;
        this.settings = settings;
        this.documents = documents;
        this.realModel = !model.stub() && !modelSettings.deepseekApiKey().isBlank();
        this.requestPath = requestPath;
        this.resultPath = resultPath;
    }

    @Override
    public void run(String... args) throws IOException {
        try (var reader = Files.newBufferedReader(requestPath); var writer = Files.newBufferedWriter(resultPath)) {
            var header = json.readTree(reader.readLine());
            List<UUID> fixtures = fixtureIds(header);
            writer.write(json.writeValueAsString(Map.of("real_model", realModel)));
            writer.newLine();
            for (String line; (line = reader.readLine()) != null;) {
                var request = json.readTree(line);
                writer.write(json.writeValueAsString(measure(request, fixtures)));
                writer.newLine();
                writer.flush();
            }
        }
    }

    private List<UUID> fixtureIds(JsonNode header) {
        if (!header.has("fixtures")) return null;
        Map<String, String> fixtures = json.convertValue(header.get("fixtures"), new TypeReference<>() {});
        List<UUID> found = documents.readyFixtureIds(fixtures);
        if (found.isEmpty() || found.size() != fixtures.size()) {
            throw new IllegalStateException("Agent 评测语料尚未全部就绪，请先导入 evals/fixtures/dataset");
        }
        return found;
    }

    private Map<String, Object> measure(JsonNode request, List<UUID> fixtures) {
        long started = System.nanoTime();
        try {
            var values = runCase(request, fixtures);
            return Map.of("value", values, "latency_ms", ChatTurn.elapsed(started));
        } catch (Exception error) {
            String reason = error instanceof ChatModel.Failure ? error.getMessage() : error.getClass().getSimpleName();
            return Map.of("error", reason, "latency_ms", ChatTurn.elapsed(started));
        }
    }

    private Object runCase(JsonNode request, List<UUID> fixtures) throws IOException {
        String operation = request.path("operation").asText();
        String question = request.path("question").asText();
        List<UUID> scope = scope(request.path("doc_ids"), fixtures);
        return switch (operation) {
            case "route" -> classify(question);
            case "retrieval" -> evidence(question, scope);
            case "multihop" -> multihop(question, scope);
            case "answer" -> answer(question, scope, request.get("evidence"));
            case "agent" -> agent(question, scope);
            default -> throw new IllegalArgumentException("未知评测步骤");
        };
    }

    private List<UUID> scope(JsonNode scope, List<UUID> fixtures) {
        if (!scope.isArray()) return fixtures;
        var requested = new ArrayList<UUID>();
        scope.forEach(id -> requested.add(UUID.fromString(id.asText())));
        return fixtures == null ? requested : requested.stream().filter(fixtures::contains).toList();
    }

    private Map<String, Object> classify(String question) {
        if (!realModel) return Map.of("skipped", true);
        var result = intent.classifyRaw(question, List.of());
        if (result == null) throw new ChatModel.Failure("意图分类未返回有效结果");
        return Map.of("route", result.route(), "plan", result.plan(),
            "tokens", result.usage().input() + result.usage().output());
    }

    private RetrievalService.Result search(String question, List<UUID> scope) {
        return retrieval.search(question, scope, settings.contextK());
    }

    private Object evidence(String question, List<UUID> scope) {
        var result = search(question, scope);
        return Map.of("docs", result.hits().stream().map(hit -> hit.hit().docName()).toList(),
            "texts", result.hits().stream().map(hit -> hit.hit().text()).toList());
    }

    private Object multihop(String question, List<UUID> scope) {
        if (!realModel) return Map.of("skipped", true);
        var result = intent.classifyRaw(question, List.of());
        if (result == null) throw new ChatModel.Failure("意图分类未返回有效结果");
        List<String> docs = new ArrayList<>();
        List<String> texts = new ArrayList<>();
        for (String hop : result.plan()) {
            var retrieved = search(hop, scope);
            retrieved.hits().forEach(hit -> docs.add(hit.hit().docName()));
            texts.add(tools.formatEvidence(retrieved, new ArrayList<>()));
        }
        return Map.of("hops", result.plan().size(), "docs", docs, "texts", texts,
            "tokens", result.usage().input() + result.usage().output());
    }

    private Object answer(String question, List<UUID> scope, JsonNode provided) throws IOException {
        if (!realModel) return Map.of("skipped", true);
        var sources = new ArrayList<Map<String, Object>>();
        String evidence = provided != null && provided.isArray() ? String.join("\n\n", json.convertValue(provided, String[].class))
            : tools.formatEvidence(search(question, scope), sources);
        var messages = new ArrayList<>(List.of(ChatIntent.message("system", Prompts.get("system")),
            ChatIntent.message("system", Prompts.get("kb")), ChatIntent.message("user", question)));
        if (!evidence.isEmpty()) wrapEvidence(question, evidence, messages);
        messages.add(ChatIntent.message("system", Prompts.get("no-tools")));
        if (provided != null && provided.isArray()) {
            messages.add(ChatIntent.message("system", "本轮证据没有引用编号。可说明依据来自给定资料，不要添加数字引用。"));
        }
        var sink = new TextSink();
        var result = model.stream(messages, List.of(), sink, 0);
        return Map.of("content", sink.text.toString(), "source_count", sources.size(),
            "tokens", result.usage().input() + result.usage().output());
    }

    private void wrapEvidence(String question, String evidence, List<Map<String, Object>> messages) throws IOException {
        String id = "seed-search";
        var call = new ChatModel.Call(id, "search_knowledge", json.writeValueAsString(Map.of("query", question)), true);
        messages.add(Payload.of("role", "assistant", "content", null, "tool_calls", List.of(call.wire())));
        messages.add(Map.of("role", "tool", "tool_call_id", id, "content", evidence));
    }

    private Object agent(String question, List<UUID> scope) throws IOException {
        if (!realModel) throw new ChatModel.Failure("Agent 评测需要真实模型");
        var capture = new EventCapture();
        chat.evaluate(question, scope, capture);
        return capture.result();
    }

    private static final class TextSink implements ChatModel.StreamSink {
        final StringBuilder text = new StringBuilder();

        public void write(String value) { text.append(value); }
        public void reasoning(String value) {}
        public void discard() { text.setLength(0); }
    }

    private final class EventCapture extends OutputStream {
        private final long started = System.nanoTime();
        private final Map<String, Object> result = Payload.of("content", "", "route", null,
            "sources", List.of(), "steps", List.of(), "first_token_ms", null, "tokens", null, "error", null);

        @Override
        public void write(int data) {
            throw new UnsupportedOperationException("评测需要完整 SSE 帧");
        }

        @Override
        public void write(byte[] data, int offset, int length) throws IOException {
            String frame = new String(data, offset, length, StandardCharsets.UTF_8);
            String[] parts = frame.split("\n", 3);
            JsonNode body = json.readTree(parts[1].substring("data: ".length()));
            accept(parts[0].substring("event: ".length()), body);
        }

        private void accept(String event, JsonNode body) {
            switch (event) {
                case "meta" -> {
                    result.put("route", body.path("route"));
                    result.put("sources", body.path("sources"));
                }
                case "trace" -> result.put("steps", body.path("steps"));
                case "retract" -> result.put("first_token_ms", null);
                case "token" -> {
                    if (result.get("first_token_ms") == null && !body.path("text").asText().isBlank()) {
                        result.put("first_token_ms", ChatTurn.elapsed(started));
                    }
                }
                case "usage" -> {
                    JsonNode total = body.path("cumulative");
                    long tokens = total.path("input_tokens").asLong() + total.path("output_tokens").asLong();
                    if (tokens > 0) result.put("tokens", tokens);
                }
                case "done" -> result.put("content", body.path("content").asText());
                case "error" -> result.put("error", body.path("message").asText());
                default -> { }
            }
        }

        Map<String, Object> result() {
            if (result.get("error") == null && ((String) result.get("content")).isBlank()) {
                result.put("error", "问答没有返回完整正文");
            }
            return result;
        }
    }
}

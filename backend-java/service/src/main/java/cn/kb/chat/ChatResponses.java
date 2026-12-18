package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.chat.ChatUsage.Tokens;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

final class ChatResponses {
    private static final Pattern TOOL_NAMES = Pattern.compile("\\b[a-z][a-z0-9_]*\\b");
    private static final Map<String, Object> SEARCH = Map.of("type", "tool_search", "execution", "client",
        "description", "加载本轮授权工具的完整定义。需调用尚未加载的工具时先搜索，可一次加载多个。",
        "parameters", Map.of("type", "object", "properties", Map.of("query", Map.of("type", "string")),
            "required", List.of("query")));

    private final ChatModel model;
    private final ObjectMapper json;

    ChatResponses(ChatModel model, ObjectMapper json) {
        this.model = model;
        this.json = json;
    }

    ChatModel.Answer stream(List<Map<String, Object>> history, List<Map<String, Object>> tools,
                           ChatModel.StreamSink sink, double temperature) throws IOException {
        Discovery search = new Discovery(history, tools);
        boolean allowsTools = !tools.isEmpty();
        Tokens usage = Tokens.EMPTY;
        while (true) {
            Completed reply = read(search, allowsTools, sink, temperature);
            usage = usage.plus(reply.usage());
            if (reply.calls().isEmpty() && reply.searches().isEmpty()) return new ChatModel.Answer(usage, List.of());
            if (!allowsTools) throw new ChatModel.Failure("模型在禁用工具时仍返回了工具调用");
            boolean ready = !reply.calls().isEmpty();
            boolean replayed = search.replay(reply.searches(), ready ? "" : reply.text());
            if (ready) return new ChatModel.Answer(usage, reply.calls());
            if (!reply.text().isEmpty()) sink.discard();
            if (!replayed) allowsTools = false;
        }
    }

    private record Completed(Tokens usage, List<ChatModel.Call> calls, List<JsonNode> searches, String text) {}

    private Completed read(Discovery search, boolean allowsTools, ChatModel.StreamSink sink, double temperature) throws IOException {
        var response = model.connect("/v1/responses", arguments(search.history, allowsTools, temperature));
        try (var stream = response.body()) {
            ChatModel.checkStatus(response.statusCode());
            var lines = stream.iterator();
            StringBuilder text = new StringBuilder();
            while (lines.hasNext()) {
                String line = lines.next();
                if (!line.startsWith("data:")) continue;
                String data = line.substring(5).strip();
                if (data.isEmpty() || "[DONE]".equals(data)) continue;
                var event = ChatModel.streamPayload(json, data);
                switch (event.path("type").asText()) {
                    case "response.output_text.delta" -> {
                        String token = event.path("delta").asText();
                        sink.write(token);
                        text.append(token);
                    }
                    case "response.completed" -> { return completed(search, event.path("response"), text.toString()); }
                    case "response.incomplete" -> throw new ChatModel.Failure("模型回答未生成完整，请重试");
                    case "response.failed", "error" -> throw new ChatModel.Failure("模型服务未完成回答");
                    default -> { }
                }
            }
            throw new ChatModel.Failure("模型流在完成前断开");
        }
    }

    private Map<String, Object> arguments(List<Map<String, Object>> history, boolean allowsTools, double temperature) {
        return Map.of("model", model.name(), "input", history.stream().flatMap(message -> input(message).stream()).toList(),
            "tools", List.of(SEARCH), "tool_choice", allowsTools ? "auto" : "none",
            "reasoning", Map.of("effort", "none"), "temperature", temperature, "stream", true);
    }

    private List<Object> input(Map<String, Object> message) {
        if (message.containsKey("type")) return List.of(message);
        Object text = message.getOrDefault("content", "");
        if ("tool".equals(message.get("role"))) {
            return List.of(Map.of("type", "function_call_output", "call_id", message.get("tool_call_id"), "output", text));
        }
        List<Object> items = new ArrayList<>();
        if (text instanceof String value && !value.isEmpty()) items.add(Map.of("role", message.get("role"), "content", value));
        if (message.get("tool_calls") instanceof List<?> calls) {
            for (Object call : calls) {
                JsonNode node = json.valueToTree(call);
                JsonNode fn = node.path("function");
                items.add(Map.of("type", "function_call", "call_id", node.path("id").asText(),
                    "name", fn.path("name").asText(), "arguments", validArguments(fn.path("arguments").asText())));
            }
        }
        return items;
    }

    private String validArguments(String args) {
        try {
            return json.readTree(args) == null ? "{}" : args;
        } catch (IOException error) {
            return "{}";
        }
    }

    private Completed completed(Discovery search, JsonNode response, String text) {
        var calls = new ArrayList<ChatModel.Call>();
        var discoveries = new ArrayList<JsonNode>();
        if ("completed".equals(response.path("status").asText())) {
            for (JsonNode item : response.path("output")) {
                String type = item.path("type").asText();
                if ("tool_search_call".equals(type)) discoveries.add(item);
                if ("function_call".equals(type)) {
                    String name = item.path("name").asText();
                    calls.add(new ChatModel.Call(item.path("call_id").asText(), name, item.path("arguments").asText(),
                        search.loaded.contains(name) && search.available.containsKey(name)));
                }
            }
        }
        JsonNode usage = response.path("usage");
        long input = usage.path("input_tokens").asLong();
        long hit = usage.path("input_tokens_details").path("cached_tokens").asLong();
        return new Completed(new Tokens(input, usage.path("output_tokens").asLong(), hit, Math.max(0, input - hit)),
            calls, discoveries, text);
    }

    private final class Discovery {
        private final Map<String, JsonNode> available = new LinkedHashMap<>();
        private final Set<String> loaded = new LinkedHashSet<>();
        private final List<Map<String, Object>> history;
        private int attempts;
        private int misses;

        Discovery(List<Map<String, Object>> history, List<Map<String, Object>> tools) {
            this.history = history;
            tools.forEach(tool -> {
                var function = (com.fasterxml.jackson.databind.node.ObjectNode) json.valueToTree(tool.get("function"));
                function.put("type", "function");
                available.put(function.path("name").asText(), function);
            });
            for (var item : history) restore(item);
            if (!available.isEmpty()) addScope();
        }

        private void restore(Map<String, Object> item) {
            if (!"tool_search_output".equals(item.get("type"))) return;
            attempts++;
            JsonNode definitions = json.valueToTree(item.get("tools"));
            definitions.forEach(tool -> loaded.add(tool.path("name").asText()));
            misses = definitions.isEmpty() ? misses + 1 : 0;
        }

        private void addScope() {
            var scope = ChatIntent.message("system", "本轮可加载的工具：" + String.join("、", available.keySet()) + "。"
                + "需要尚未加载的工具时，用 tool_search 搜索工具名；已加载的工具直接调用。");
            if (!history.contains(scope)) history.add(scope);
        }

        boolean replay(List<JsonNode> searches, String draft) {
            if (searches.isEmpty() || misses >= 2 || available.isEmpty() || attempts + searches.size() > available.size() + 1) {
                return false;
            }
            if (!draft.isEmpty()) history.add(ChatIntent.message("assistant", draft));
            for (JsonNode call : searches) append(call);
            return true;
        }

        private void append(JsonNode call) {
            String id = call.path("call_id").asText();
            if (id.isBlank() || !"client".equals(call.path("execution").asText())) {
                throw new ChatModel.Failure("模型返回了无效的工具搜索请求");
            }
            JsonNode arguments = call.path("arguments");
            var matcher = TOOL_NAMES.matcher(arguments.path("query").asText().toLowerCase(java.util.Locale.ROOT));
            var matches = new ArrayList<JsonNode>();
            while (matcher.find()) {
                String name = matcher.group();
                if (available.containsKey(name) && loaded.add(name)) matches.add(available.get(name));
            }
            attempts++;
            misses = matches.isEmpty() ? misses + 1 : 0;
            history.add(Payload.of("type", "tool_search_call", "execution", "client", "call_id", id,
                "arguments", arguments.isMissingNode() ? null : arguments));
            history.add(Map.of("type", "tool_search_output", "execution", "client", "call_id", id, "tools", matches));
        }
    }
}

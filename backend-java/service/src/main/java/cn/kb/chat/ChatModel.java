package cn.kb.chat;

import cn.kb.common.HttpRetry;
import cn.kb.common.Payload;
import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.chat.ChatUsage.Tokens;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
final class ChatModel {
    private static final Logger LOG = LoggerFactory.getLogger(ChatModel.class);
    interface StreamSink {
        void write(String text) throws IOException;
        void reasoning(String text) throws IOException;
        void discard() throws IOException;
    }

    record Call(String id, String name, String arguments, boolean schemaLoaded) {
        Map<String, Object> wire() {
            return Map.of("id", id, "type", "function", "function", Map.of("name", name, "arguments", arguments));
        }
    }

    record Answer(Tokens usage, List<Call> calls) {}
    record Completion(String content, Tokens usage) {}
    private final Settings settings;
    private final ObjectMapper json;
    private final ChatResponses responses;
    private final boolean officialDeepSeek;
    private final boolean useResponses;
    private final double temperature;
    private final LangfuseTrace trace;
    private final HttpRetry retry;
    private final HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

    @Autowired
    ChatModel(Settings settings, ObjectMapper json, LangfuseTrace trace,
              @Value("${LLM_DEFERRED_TOOLS:}") String deferredTools,
              @Value("${LLM_TEMPERATURE:0.2}") double temperature) {
        this(settings, json, trace, deferredTools, temperature, HttpRetry.defaults());
    }

    ChatModel(Settings settings, ObjectMapper json, LangfuseTrace trace, String deferredTools, double temperature,
              HttpRetry retry) {
        this.settings = settings;
        this.json = json;
        this.temperature = temperature;
        this.trace = trace;
        this.retry = retry;
        this.responses = new ChatResponses(this, json);
        officialDeepSeek = "api.deepseek.com".equalsIgnoreCase(URI.create(settings.llmBaseUrl()).getHost());
        boolean enabled = deferredTools.isBlank() ? officialDeepSeek : Boolean.parseBoolean(deferredTools);
        useResponses = "deepseek-flash".equals(settings.llmModel()) && enabled;
    }

    String name() { return settings.llmModel(); }

    boolean stub() {
        return "stub".equals(settings.llmProvider());
    }

    Completion complete(List<Map<String, Object>> messages, int tokenLimit, String model, boolean structured,
                        int timeout) {
        var arguments = base(structured ? jsonMessages(messages) : messages, model, 0.0);
        arguments.put("max_tokens", tokenLimit);
        // 短任务的输出预算用于标题或结构化正文。
        if (officialDeepSeek) arguments.put("thinking", Map.of("type", "disabled"));
        if (structured) arguments.put("response_format", Map.of("type", "json_object"));
        try (var observation = trace.generation("llm.completion", model)) {
            observation.input(arguments);
            try {
                var result = completeRequest(arguments, timeout);
                observation.output(result.content());
                recordUsage(observation, result.usage());
                return result;
            } catch (Failure error) {
                observation.failure(error.getMessage());
                throw error;
            }
        }
    }

    private Completion completeRequest(Map<String, ?> arguments, int timeout) {
        JsonNode result = post("/v1/chat/completions", arguments, timeout);
        JsonNode choice = result.path("choices").path(0);
        String content = choice.path("message").path("content").asText();
        String finish = choice.path("finish_reason").asText();
        if (content.isBlank() || "length".equals(finish) || "content_filter".equals(finish)) {
            throw new Failure("模型未完成文本生成");
        }
        return new Completion(content, Tokens.from(result.path("usage")));
    }

    private static List<Map<String, Object>> jsonMessages(List<Map<String, Object>> messages) {
        var prepared = new ArrayList<>(messages);
        if (!prepared.isEmpty() && "system".equals(prepared.get(0).get("role"))) {
            var system = new LinkedHashMap<>(prepared.get(0));
            system.put("content", system.get("content") + "\n输出必须是有效的 JSON 对象。");
            prepared.set(0, system);
        } else {
            prepared.add(0, Map.of("role", "system", "content", "只输出一个有效的 JSON 对象。"));
        }
        return prepared;
    }

    JsonNode post(String path, Map<String, ?> arguments, int seconds) {
        RuntimeException last = null;
        for (int attempt = 1; attempt <= retry.attempts(); attempt++) {
            long started = System.nanoTime();
            try {
                var response = client.send(request(path, arguments, seconds),
                    HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
                int status = response.statusCode();
                if (HttpRetry.retryableStatus(status)) {
                    last = new Failure("模型请求失败（HTTP " + status + "）");
                    if (attempt >= retry.attempts()) throw last;
                    long delay = retry.delayMs(attempt, retryAfter(response));
                    LOG.warn("模型请求第 {} 次失败（HTTP {}），{}ms 后重试", attempt, status, delay);
                    retry.waitBeforeRetry(delay);
                    continue;
                }
                if (status >= 400) throw new Failure("模型请求失败（HTTP " + status + "）");
                long elapsedMs = (System.nanoTime() - started) / 1_000_000;
                if (retry.isSlow(elapsedMs)) LOG.warn("模型请求慢 耗时={}ms", elapsedMs);
                try {
                    return json.readTree(response.body());
                } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
                    last = new Failure("模型返回了无法读取的响应");
                    if (attempt >= retry.attempts()) throw last;
                    retry.waitBeforeRetry(retry.delayMs(attempt, null));
                }
            } catch (IOException error) {
                last = new Failure("模型请求失败");
                if (HttpRetry.isTimeout(error) || attempt >= retry.attempts()) throw last;
                LOG.warn("模型请求第 {} 次失败：{}，稍后重试", attempt, error.getClass().getSimpleName());
                retry.waitBeforeRetry(retry.delayMs(attempt, null));
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                throw new Failure("模型请求已中止");
            }
        }
        throw last == null ? new Failure("模型请求失败") : last;
    }

    private static Long retryAfter(HttpResponse<?> response) {
        return HttpRetry.retryAfterMs(response.headers().firstValue("Retry-After").orElse(null));
    }

    Answer stream(List<Map<String, Object>> messages, List<Map<String, Object>> tools, StreamSink sink)
            throws IOException {
        return stream(messages, tools, sink, temperature);
    }

    Answer stream(List<Map<String, Object>> messages, List<Map<String, Object>> tools, StreamSink sink,
                  double samplingTemperature) throws IOException {
        if (stub()) return stubStream(messages, sink);
        try (var observation = trace.generation(useResponses ? "deepseek.responses" : "llm.stream", name())) {
            return streamObserved(messages, tools, sink, samplingTemperature, observation);
        }
    }

    private Answer streamObserved(List<Map<String, Object>> messages, List<Map<String, Object>> tools, StreamSink sink,
                                  double temperature, LangfuseTrace.Observation observation) throws IOException {
        observation.input(Map.of("messages", messages, "tools", tools, "temperature", temperature));
        var capture = observation.recording() ? new Capture(sink) : null;
        try {
            var result = streamProvider(messages, tools, capture == null ? sink : capture, temperature);
            recordUsage(observation, result.usage());
            if (capture != null) {
                observation.output(Map.of("content", capture.text.toString(), "reasoning", capture.thought.toString(),
                    "tool_calls", result.calls().stream().map(Call::wire).toList()));
            }
            return result;
        } catch (Failure error) {
            observation.failure(error.getMessage());
            throw error;
        } catch (UncheckedIOException error) {
            observation.failure("模型流读取失败");
            throw new Failure("模型流在完成前断开");
        }
    }

    private static void recordUsage(LangfuseTrace.Observation observation, Tokens tokens) {
        observation.usage(tokens.input(), tokens.output(), tokens.hit(), tokens.miss());
    }

    private static final class Capture implements StreamSink {
        private final StreamSink sink;
        private final StringBuilder text = new StringBuilder();
        private final StringBuilder thought = new StringBuilder();

        Capture(StreamSink sink) { this.sink = sink; }

        public void write(String token) throws IOException { text.append(token); sink.write(token); }
        public void reasoning(String token) throws IOException { thought.append(token); sink.reasoning(token); }
        public void discard() throws IOException { text.setLength(0); sink.discard(); }
    }

    private Answer streamProvider(List<Map<String, Object>> messages, List<Map<String, Object>> tools, StreamSink sink,
                                  double samplingTemperature) throws IOException {
        if (useResponses) return responses.stream(messages, tools, sink, samplingTemperature);
        Map<String, Object> args = base(messages, settings.llmModel(), samplingTemperature);
        args.put("stream", true);
        args.put("stream_options", Map.of("include_usage", true));
        if (!tools.isEmpty()) args.put("tools", tools);
        var response = connect("/v1/chat/completions", args);
        try (var lines = response.body()) {
            checkStatus(response.statusCode());
            return parseStream(json, lines.iterator(), sink);
        }
    }

    HttpResponse<java.util.stream.Stream<String>> connect(String path, Map<String, Object> args) {
        RuntimeException last = null;
        for (int attempt = 1; attempt <= retry.attempts(); attempt++) {
            try {
                var response = client.send(request(path, args, 60), HttpResponse.BodyHandlers.ofLines());
                if (HttpRetry.retryableStatus(response.statusCode())) {
                    response.body().close();
                    last = new Failure("模型请求失败（HTTP " + response.statusCode() + "）");
                    if (attempt >= retry.attempts()) throw last;
                    long delay = retry.delayMs(attempt, retryAfter(response));
                    LOG.warn("模型流请求第 {} 次失败（HTTP {}），{}ms 后重试", attempt, response.statusCode(), delay);
                    retry.waitBeforeRetry(delay);
                    continue;
                }
                return response;
            } catch (IOException error) {
                last = new Failure("模型请求失败");
                if (HttpRetry.isTimeout(error) || attempt >= retry.attempts()) throw last;
                LOG.warn("模型流请求第 {} 次失败：{}，稍后重试", attempt, error.getClass().getSimpleName());
                retry.waitBeforeRetry(retry.delayMs(attempt, null));
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                throw new Failure("模型请求已中止");
            }
        }
        throw last == null ? new Failure("模型请求失败") : last;
    }

    static Answer parseStream(ObjectMapper json, java.util.Iterator<String> lines, StreamSink sink) throws IOException {
        Map<Integer, Delta> calls = new LinkedHashMap<>();
        Tokens usage = Tokens.EMPTY;
        boolean finished = false;
        while (lines.hasNext()) {
            String line = lines.next();
            if (!line.startsWith("data:")) continue;
            String data = line.substring(5).strip();
            if (data.isEmpty()) continue;
            if (data.equals("[DONE]")) {
                finished = true;
                break;
            }
            JsonNode chunk = streamPayload(json, data);
            if (chunk.hasNonNull("error")) throw new Failure("模型服务未完成回答");
            if (chunk.hasNonNull("usage")) usage = Tokens.from(chunk.path("usage"));
            JsonNode choice = chunk.path("choices").path(0);
            String reason = choice.path("finish_reason").asText("");
            if ("length".equals(reason) || "content_filter".equals(reason)) {
                throw new Failure("模型回答未生成完整，请重试");
            }
            finished |= !reason.isBlank();
            readDelta(choice.path("delta"), calls, sink);
        }
        if (!finished) throw new Failure("模型流在完成前断开");
        return new Answer(usage, calls.values().stream().map(Delta::build).toList());
    }

    static JsonNode streamPayload(ObjectMapper json, String data) {
        try {
            JsonNode payload = json.readTree(data);
            if (payload != null && payload.isObject()) return payload;
        } catch (com.fasterxml.jackson.core.JsonProcessingException error) {
            // 供应商响应损坏走失败分支，IOException 留给写客户端连接失败。
        }
        throw new Failure("模型返回了无法读取的流式数据");
    }

    private static void readDelta(JsonNode delta, Map<Integer, Delta> calls, StreamSink sink) throws IOException {
        String reasoning = delta.path("reasoning_content").asText("");
        if (!reasoning.isEmpty()) sink.reasoning(reasoning);
        String token = delta.path("content").asText("");
        if (!token.isEmpty()) sink.write(token);
        delta.path("tool_calls").forEach(call ->
            calls.computeIfAbsent(call.path("index").asInt(), key -> new Delta()).add(call));
    }

    private static final class Delta {
        private final StringBuilder id = new StringBuilder();
        private final StringBuilder name = new StringBuilder();
        private final StringBuilder args = new StringBuilder();

        void add(JsonNode delta) {
            id.append(delta.path("id").asText(""));
            name.append(delta.path("function").path("name").asText(""));
            args.append(delta.path("function").path("arguments").asText(""));
        }

        Call build() {
            return new Call(id.toString(), name.toString(), args.toString(), true);
        }
    }

    private Answer stubStream(List<Map<String, Object>> messages, StreamSink sink) throws IOException {
        var reversed = new ArrayList<>(messages);
        java.util.Collections.reverse(reversed);
        String raw = reversed.stream().filter(item -> "user".equals(item.get("role")))
            .map(item -> (String) item.get("content")).findFirst().orElse("");
        String question = raw.substring(raw.lastIndexOf("问题：") < 0 ? 0 : raw.lastIndexOf("问题：") + 3);
        String text = "【stub 模型】本地链路已通，检索结果见右侧引用。\n\n收到问题：" + question
            + "\n\n配置 DEEPSEEK_API_KEY 并将 LLM_PROVIDER 设为 deepseek 后，由真实模型作答。";
        return emitStub(text, sink);
    }

    private Answer emitStub(String text, StreamSink sink) throws IOException {
        int[] points = text.codePoints().toArray();
        for (int start = 0; start < points.length; start += 12) {
            try {
                Thread.sleep(10);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                throw new IOException("流式响应已中止", error);
            }
            sink.write(new String(points, start, Math.min(points.length - start, 12)));
        }
        return new Answer(Tokens.EMPTY, List.of());
    }

    private Map<String, Object> base(List<Map<String, Object>> messages, String model, double temperature) {
        return Payload.of("model", model, "messages", messages, "temperature", temperature);
    }

    private HttpRequest request(String path, Map<String, ?> args, int timeout) throws IOException {
        if (settings.deepseekApiKey().isBlank()) throw new Failure("未配置 DEEPSEEK_API_KEY");
        String base = settings.llmBaseUrl().replaceFirst("/+$", "");
        if (base.endsWith("/v1") && path.startsWith("/v1/")) path = path.substring(3);
        return HttpRequest.newBuilder(URI.create(base + path)).timeout(Duration.ofSeconds(timeout))
            .header("Authorization", "Bearer " + settings.deepseekApiKey()).header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(json.writeValueAsString(args), StandardCharsets.UTF_8)).build();
    }

    static void checkStatus(int status) {
        if (status >= 400) throw new Failure("模型请求失败（HTTP " + status + "）");
    }

    static final class Failure extends RuntimeException {
        Failure(String message) { super(message); }
    }
}

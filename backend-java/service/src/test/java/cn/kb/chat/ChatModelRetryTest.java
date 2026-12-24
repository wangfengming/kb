package cn.kb.chat;

import cn.kb.common.HttpRetry;
import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.common.trace.TraceSettings;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.StandardEnvironment;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ChatModelRetryTest {
    private static final String COMPLETION = """
        {"choices":[{"message":{"content":"回答"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":2}}""";
    private static final String STREAM = """
        data: {"choices":[{"delta":{"content":"正文"}}]}

        data: {"choices":[{"finish_reason":"stop"}]}

        data: [DONE]

        """;
    private final ObjectMapper json = new ObjectMapper();

    @Test
    void retriesRateLimitThenSucceeds() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            if (requests.incrementAndGet() == 1) reply(exchange, 429, "{}", "Retry-After", "0");
            else reply(exchange, 200, COMPLETION);
        });
        try {
            var result = model(server).complete(messages(), 64, "test", false, 8);
            assertEquals("回答", result.content());
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void retriesServerErrorAndGivesUpAfterThreeAttempts() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            reply(exchange, 500, "{}");
        });
        try {
            assertThrows(ChatModel.Failure.class, () -> model(server).complete(messages(), 64, "test", false, 8));
            assertEquals(3, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void doesNotRetryClientErrors() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            reply(exchange, 400, "{\"error\":\"bad\"}");
        });
        try {
            assertThrows(ChatModel.Failure.class, () -> model(server).complete(messages(), 64, "test", false, 8));
            assertEquals(1, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void streamRetriesUnavailableResponseBeforeReadingBody() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            if (requests.incrementAndGet() == 1) reply(exchange, 503, "{}");
            else reply(exchange, 200, STREAM);
        });
        try {
            var text = new StringBuilder();
            var answer = model(server).stream(messages(), List.of(), new ChatModel.StreamSink() {
                public void write(String token) { text.append(token); }
                public void reasoning(String token) {}
                public void discard() { text.setLength(0); }
            });
            assertTrue(answer.calls().isEmpty());
            assertEquals("正文", text.toString());
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    private ChatModel model(HttpServer server) {
        var settings = new Settings(Path.of("var"), "http://127.0.0.1:9200", "kb_java_test", "stub", "test", "stub", "test",
            "", "", "deepseek", "test-model", "http://127.0.0.1:" + server.getAddress().getPort(), "key",
            false, false, 8000, 16000, 200);
        return new ChatModel(settings, json, trace(), "", 0.2, HttpRetry.immediate());
    }

    private static List<Map<String, Object>> messages() {
        return List.of(Map.of("role", "user", "content", "问题"));
    }

    private interface Handler {
        void handle(HttpExchange exchange) throws IOException;
    }

    private static HttpServer server(Handler handler) throws IOException {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/chat/completions", handler::handle);
        server.start();
        return server;
    }

    private static void reply(HttpExchange exchange, int status, String body, String... headers) throws IOException {
        try (exchange) {
            exchange.getRequestBody().readAllBytes();
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            for (int i = 0; i + 1 < headers.length; i += 2) exchange.getResponseHeaders().set(headers[i], headers[i + 1]);
            exchange.sendResponseHeaders(status, bytes.length);
            exchange.getResponseBody().write(bytes);
        }
    }

    private static LangfuseTrace trace() {
        var tracing = new TraceSettings(false, "", "", "", "", "", "", 0, 0, 0, "");
        return new LangfuseTrace(tracing, new StandardEnvironment(), new ObjectMapper());
    }
}

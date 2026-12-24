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
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.StandardEnvironment;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ChatToolsCacheTest {
    private final ObjectMapper json = new ObjectMapper();

    @Test
    void reusesCachedWebSearchResults() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            reply(exchange, 200, """
                {"results":[{"title":"标题","url":"https://example.com/a","content":"摘要"}]}""");
        });
        try {
            var tools = tools(server);
            var first = search(tools, "制度", 3);
            var second = search(tools, "制度", 3);
            assertEquals(1, requests.get());
            assertEquals(first.evidence(), second.evidence());
            assertTrue(first.evidence().contains("标题"));
            assertEquals(1, first.evidence().split("\\[1]").length - 1);
        } finally {
            server.stop(0);
        }
    }

    @Test
    void doesNotCacheWebSearchFailure() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            if (requests.incrementAndGet() == 1) reply(exchange, 400, "{\"message\":\"bad\"}");
            else reply(exchange, 200, """
                {"results":[{"title":"标题","url":"https://example.com/a","content":"摘要"}]}""");
        });
        try {
            var tools = tools(server);
            var failed = search(tools, "制度", 3);
            assertEquals("", failed.evidence());
            assertTrue(failed.summary().contains("HTTP 400"));
            var retried = search(tools, "制度", 3);
            assertTrue(retried.evidence().contains("标题"));
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void coalescesConcurrentWebSearchMisses() throws Exception {
        var requests = new AtomicInteger();
        var release = new CountDownLatch(1);
        var server = server(exchange -> {
            requests.incrementAndGet();
            try {
                release.await(5, TimeUnit.SECONDS);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
            }
            reply(exchange, 200, """
                {"results":[{"title":"标题","url":"https://example.com/a","content":"摘要"}]}""");
        });
        try {
            var tools = tools(server);
            var results = new ChatTools.Result[2];
            Thread first = new Thread(() -> results[0] = search(tools, "制度", 3));
            first.start();
            waitUntil(() -> requests.get() == 1);
            Thread second = new Thread(() -> results[1] = search(tools, "制度", 3));
            second.start();
            waitUntil(() -> second.getState() == Thread.State.WAITING);
            release.countDown();
            first.join(3000);
            second.join(3000);
            assertEquals(1, requests.get());
            assertEquals(results[0].evidence(), results[1].evidence());
            assertTrue(results[0].evidence().contains("标题"));
        } finally {
            server.stop(0);
        }
    }

    @Test
    void readUrlReusesCachedPageAndSingleCitation() {
        var fetches = new AtomicInteger();
        var client = new PublicWebClient(url -> {
            fetches.incrementAndGet();
            return new PublicWebClient.Page("页面标题", "正文");
        }, 900);
        var settings = settings(0);
        var model = new ChatModel(settings, json, trace(), "", 0.2, HttpRetry.immediate());
        var tools = new ChatTools(null, model, json, null, null, settings, client, "", 900, 6000, 1000, 6000);
        var sources = new ArrayList<Map<String, Object>>();
        var context = new ChatTools.Context(null, null, sources, 0, new ChatTools.Memo());
        var call = new ChatModel.Call("id", "read_url", "{\"url\":\"https://example.com/a\"}", true);
        var first = tools.run(call, context);
        var second = tools.run(call, context);
        assertEquals(1, fetches.get());
        assertEquals(first.evidence(), second.evidence());
        assertEquals(1, sources.size());
        assertTrue(first.usedWeb());
    }

    @Test
    void evaluationEvidenceIsEmptyWhenNothingMatched() {
        var settings = settings(0);
        var model = new ChatModel(settings, json, trace(), "", 0.2, HttpRetry.immediate());
        var tools = new ChatTools(null, model, json, null, null, settings,
            new PublicWebClient(url -> new PublicWebClient.Page("", ""), 0), "", 0, 6000, 1000, 6000);
        var result = new cn.kb.retrieval.RetrievalService.Result(List.of(), "没有命中", false, "no_match");
        assertEquals("", tools.formatEvidence(result, new ArrayList<>()));
    }

    private ChatTools.Result search(ChatTools tools, String query, int count) {
        var context = new ChatTools.Context(null, null, new ArrayList<>(), 0, new ChatTools.Memo());
        var call = new ChatModel.Call("id", "web_search",
            "{\"query\":\"" + query + "\",\"count\":" + count + "}", true);
        return tools.run(call, context);
    }

    private ChatTools tools(HttpServer server) {
        var settings = settings(server.getAddress().getPort());
        var model = new ChatModel(settings, json, trace(), "", 0.2, HttpRetry.immediate());
        var webClient = new PublicWebClient(url -> new PublicWebClient.Page("", ""), 900);
        return new ChatTools(null, model, json, null, null, settings, webClient, "", 900, 6000, 1000, 6000);
    }

    private interface Handler {
        void handle(HttpExchange exchange) throws IOException;
    }

    private static HttpServer server(Handler handler) throws IOException {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/tools/search", handler::handle);
        server.start();
        return server;
    }

    private static void reply(HttpExchange exchange, int status, String body) throws IOException {
        try (exchange) {
            exchange.getRequestBody().readAllBytes();
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, bytes.length);
            exchange.getResponseBody().write(bytes);
        }
    }

    private static void waitUntil(java.util.function.BooleanSupplier condition) throws InterruptedException {
        for (int i = 0; i < 300 && !condition.getAsBoolean(); i++) Thread.sleep(10);
        assertTrue(condition.getAsBoolean());
    }

    private static Settings settings(int port) {
        return new Settings(Path.of("var"), "http://127.0.0.1:9200", "kb_java_test", "stub", "test", "stub", "test",
            "", "", "deepseek", "test-model", "http://127.0.0.1:" + port, "key", true, true, 8000, 16000, 200);
    }

    private static LangfuseTrace trace() {
        var tracing = new TraceSettings(false, "", "", "", "", "", "", 0, 0, 0, "");
        return new LangfuseTrace(tracing, new StandardEnvironment(), new ObjectMapper());
    }
}

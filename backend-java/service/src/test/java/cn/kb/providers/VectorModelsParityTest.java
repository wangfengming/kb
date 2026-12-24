package cn.kb.providers;

import cn.kb.common.HttpRetry;
import cn.kb.common.SearchSettings;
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
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.StandardEnvironment;
import org.springframework.web.client.RestClientResponseException;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class VectorModelsParityTest {
    private static final String EMBEDDING_PATH = "/api/v1/services/embeddings/text-embedding/text-embedding";
    private static final String RERANK_PATH = "/api/v1/services/rerank/text-rerank/text-rerank";
    private static final String RESPONSE = "{\"output\":{\"embeddings\":[{\"text_index\":0,\"embedding\":[1"
        + ",0".repeat(Settings.EMBEDDING_DIM - 1) + "]}]}}";

    @Test
    void retriesRateLimitThenSucceeds() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            if (requests.get() == 1) reply(exchange, 429, "{}", "Retry-After", "0");
            else reply(exchange, 200, RESPONSE);
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            assertEquals(1, models.embed(List.of("x"), "document").size());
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
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            assertThrows(RestClientResponseException.class, () -> models.embed(List.of("x"), "document"));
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
            reply(exchange, 400, "{\"message\":\"bad\"}");
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            assertThrows(RestClientResponseException.class, () -> models.embed(List.of("x"), "document"));
            assertEquals(1, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void reusesCachedQueryVectorAndIgnoresSurroundingSpaces() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            reply(exchange, 200, RESPONSE);
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            assertEquals(models.embedQuery(" 制度 "), models.embedQuery("制度"));
            assertEquals(1, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void coalescesConcurrentQueryMisses() throws Exception {
        var requests = new AtomicInteger();
        var release = new CountDownLatch(1);
        var server = server(exchange -> {
            requests.incrementAndGet();
            try {
                release.await(5, TimeUnit.SECONDS);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
            }
            reply(exchange, 200, RESPONSE);
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            var results = new String[2];
            Thread first = new Thread(() -> results[0] = models.embedQuery("q"));
            first.start();
            waitUntil(() -> requests.get() == 1);
            Thread second = new Thread(() -> results[1] = models.embedQuery("q"));
            second.start();
            Thread.sleep(100);
            release.countDown();
            first.join(3000);
            second.join(3000);
            assertEquals(1, requests.get());
            assertEquals(results[0], results[1]);
        } finally {
            server.stop(0);
        }
    }

    @Test
    void doesNotCacheQueryFailure() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            if (requests.incrementAndGet() == 1) reply(exchange, 400, "{\"message\":\"bad\"}");
            else reply(exchange, 200, RESPONSE);
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            assertThrows(RestClientResponseException.class, () -> models.embedQuery("q"));
            assertEquals(models.embedQuery("q"), models.embedQuery("q"));
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void disabledCacheStillRequestsEachTime() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            reply(exchange, 200, RESPONSE);
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 0, HttpRetry.immediate());
            models.embedQuery("q");
            models.embedQuery("q");
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void queryKeyChangesWithEmbeddingModel() throws IOException {
        var requests = new AtomicInteger();
        var server = server(exchange -> {
            requests.incrementAndGet();
            reply(exchange, 200, RESPONSE);
        }, EMBEDDING_PATH);
        try {
            var first = models(server, "model-a", 300, HttpRetry.immediate());
            var second = models(server, "model-b", 300, HttpRetry.immediate());
            first.embedQuery("q");
            second.embedQuery("q");
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void rerankTimeoutIsNotRetried() throws IOException {
        var requests = new AtomicInteger();
        var release = new CountDownLatch(1);
        var server = server(exchange -> {
            requests.incrementAndGet();
            await(release);
            reply(exchange, 200, "{\"output\":{\"results\":[{\"index\":0,\"relevance_score\":0.9}]}}");
        }, RERANK_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate(), 0.3);
            assertThrows(RuntimeException.class, () -> models.rerank("q", List.of("doc")));
            assertEquals(1, requests.get());
        } finally {
            release.countDown();
            server.stop(0);
        }
    }

    @Test
    void memoryRecallIsCachedAndDoesNotRetryOnFailure() throws Exception {
        var requests = new AtomicInteger();
        var release = new CountDownLatch(1);
        var done = new CountDownLatch(1);
        var server = server(exchange -> {
            if (requests.incrementAndGet() == 1) await(release);
            try {
                reply(exchange, 200, RESPONSE);
            } finally {
                done.countDown();
            }
        }, EMBEDDING_PATH);
        try {
            var models = models(server, "test", 300, HttpRetry.immediate());
            assertThrows(RuntimeException.class, () -> models.embedForMemoryRecall("q"));
            assertEquals(1, requests.get());
            release.countDown();
            assertTrue(done.await(3, TimeUnit.SECONDS));
            models.embedForMemoryRecall("q");
            models.embedForMemoryRecall("q");
            assertEquals(2, requests.get());
        } finally {
            release.countDown();
            server.stop(0);
        }
    }

    private static void await(CountDownLatch latch) {
        try {
            latch.await(5, TimeUnit.SECONDS);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }

    interface Handler {
        void handle(HttpExchange exchange) throws IOException;
    }

    private static HttpServer server(Handler handler, String path) throws IOException {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(path, exchange -> handler.handle(exchange));
        server.start();
        return server;
    }

    private static void reply(HttpExchange exchange, int status, String json, String... headers) throws IOException {
        try (exchange) {
            exchange.getRequestBody().readAllBytes();
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            for (int i = 0; i + 1 < headers.length; i += 2) exchange.getResponseHeaders().set(headers[i], headers[i + 1]);
            byte[] body = json.getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(status, body.length);
            exchange.getResponseBody().write(body);
        }
    }

    private static void waitUntil(java.util.function.BooleanSupplier condition) throws InterruptedException {
        for (int i = 0; i < 300 && !condition.getAsBoolean(); i++) Thread.sleep(10);
        assertTrue(condition.getAsBoolean());
    }

    private static VectorModels models(HttpServer server, String embeddingModel, double cacheTtl, HttpRetry retry) {
        return models(server, embeddingModel, cacheTtl, retry, 1.5);
    }

    private static VectorModels models(HttpServer server, String embeddingModel, double cacheTtl, HttpRetry retry,
                                       double rerankTimeout) {
        var settings = new Settings(Path.of("var"), "", "kb_java_test", "bailian", embeddingModel, "bailian", "test",
            "http://127.0.0.1:" + server.getAddress().getPort(), "test-key", "stub", "test", "", "", false, false, 0, 0, 0);
        var search = new SearchSettings(0, 0, 0, 0, 0, 0, 0, 0, 0, rerankTimeout, 0, 0, 0);
        var tracing = new TraceSettings(false, "", "", "", "", "", "", 0, 0, 0, "");
        return new VectorModels(settings, search, new LangfuseTrace(tracing, new StandardEnvironment(), new ObjectMapper()),
            500, cacheTtl, 256, retry);
    }
}

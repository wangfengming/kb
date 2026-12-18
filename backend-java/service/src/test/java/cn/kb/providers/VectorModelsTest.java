package cn.kb.providers;

import cn.kb.common.SearchSettings;
import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.common.trace.TraceSettings;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.http.HttpTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.core.env.StandardEnvironment;
import org.springframework.web.client.RestClientException;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

class VectorModelsTest {
    private static final String EMBEDDING_PATH = "/api/v1/services/embeddings/text-embedding/text-embedding";
    private static final String RERANK_PATH = "/api/v1/services/rerank/text-rerank/text-rerank";
    private static final byte[] RESPONSE = ("{\"output\":{\"embeddings\":[{\"text_index\":0,\"embedding\":[1"
        + ",0".repeat(Settings.EMBEDDING_DIM - 1) + "]}]}}").getBytes(StandardCharsets.UTF_8);

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void timesOutMemoryRecallWithoutShorteningDocumentEmbedding(boolean stallBody) throws IOException {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var stalled = new CountDownLatch(1);
        server.createContext(EMBEDDING_PATH, exchange -> answerAfterDelay(exchange, stallBody, stalled));
        server.start();
        try {
            var models = models(server.getAddress().getPort());
            var failure = assertTimeoutPreemptively(Duration.ofSeconds(3),
                () -> assertThrows(RestClientException.class, () -> models.embedForMemoryRecall("测试")));
            assertEquals(0, stalled.getCount(), "请求必须进入预期的停顿阶段");
            // 响应头已到时，Spring 通过关闭响应流触发 IOException。
            Class<? extends IOException> cause = stallBody ? IOException.class : HttpTimeoutException.class;
            assertInstanceOf(cause, failure.getMostSpecificCause());
            assertEquals(1, models.embed(List.of("测试"), "document").size());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void rejectsSuccessfulHttpResponsesWithInvalidModelResults() throws IOException {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(EMBEDDING_PATH, exchange -> reply(exchange, "{\"output\":{\"embeddings\":null}}"));
        server.createContext(RERANK_PATH, exchange -> reply(exchange, "{\"output\":{\"results\":[{\"relevance_score\":0.9}]}}"));
        server.start();
        try {
            var models = models(server.getAddress().getPort());
            var embedding = assertThrows(IllegalStateException.class, () -> models.embed(List.of("测试"), "query"));
            assertEquals("embedding 返回条数与请求不一致", embedding.getMessage());
            var rerank = assertThrows(IllegalStateException.class, () -> models.rerank("测试", List.of("候选")));
            assertEquals("rerank 返回的候选序号无效", rerank.getMessage());
        } finally {
            server.stop(0);
        }
    }

    private static void reply(HttpExchange exchange, String json) throws IOException {
        try (exchange) {
            exchange.getRequestBody().readAllBytes();
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            byte[] body = json.getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, body.length);
            exchange.getResponseBody().write(body);
        }
    }

    private static void answerAfterDelay(HttpExchange exchange, boolean stallBody, CountDownLatch stalled) throws IOException {
        try (exchange) {
            exchange.getRequestBody().readAllBytes();
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            if (stallBody) {
                exchange.sendResponseHeaders(200, RESPONSE.length);
                exchange.getResponseBody().write(RESPONSE[0]);
                exchange.getResponseBody().flush();
            }
            stalled.countDown();
            Thread.sleep(1000);
            if (!stallBody) exchange.sendResponseHeaders(200, RESPONSE.length);
            int offset = stallBody ? 1 : 0;
            exchange.getResponseBody().write(RESPONSE, offset, RESPONSE.length - offset);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }

    private static VectorModels models(int port) {
        var settings = new Settings(Path.of("var"), "", "kb_java_test", "bailian", "test", "bailian", "test",
            "http://127.0.0.1:" + port, "test-key", "stub", "test", "", "", false, false, 0, 0, 0);
        var search = new SearchSettings(0, 0, 0, 0, 0, 0, 0, 0, 0, 1.5, 0, 0, 0);
        var tracing = new TraceSettings(false, "", "", "", "", "", "", 0, 0, 0, "");
        return new VectorModels(settings, search, new LangfuseTrace(tracing, new StandardEnvironment(), new ObjectMapper()),
            500);
    }
}

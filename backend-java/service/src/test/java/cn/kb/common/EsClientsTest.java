package cn.kb.common;

import com.fasterxml.jackson.databind.JsonNode;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class EsClientsTest {
    @Test
    void retriesOnceAfterConnectionReset() throws IOException {
        var requests = new AtomicInteger();
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/_search", exchange -> {
            exchange.getRequestBody().readAllBytes();
            if (requests.incrementAndGet() == 1) {
                exchange.close();
                return;
            }
            answer(exchange, "{\"hits\":{\"hits\":[]}}");
        });
        server.start();
        try {
            var client = EsClients.build("http://127.0.0.1:" + server.getAddress().getPort(), 5);
            JsonNode result = client.post().uri("/_search").body(java.util.Map.of("query", java.util.Map.of())).retrieve()
                .body(JsonNode.class);
            assertEquals(0, result.path("hits").path("hits").size());
            assertEquals(2, requests.get());
        } finally {
            server.stop(0);
        }
    }

    @Test
    void doesNotRetryTimeouts() throws IOException {
        var requests = new AtomicInteger();
        var release = new java.util.concurrent.CountDownLatch(1);
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/_search", exchange -> {
            requests.incrementAndGet();
            try {
                release.await(5, java.util.concurrent.TimeUnit.SECONDS);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
            }
            try (exchange) {
                byte[] body = "{\"hits\":{\"hits\":[]}}".getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var client = EsClients.build("http://127.0.0.1:" + server.getAddress().getPort(), 0.3);
            assertThrows(RuntimeException.class, () -> client.post().uri("/_search")
                .body(java.util.Map.of()).retrieve().body(JsonNode.class));
            assertEquals(1, requests.get());
        } finally {
            release.countDown();
            server.stop(0);
        }
    }

    private static void answer(HttpExchange exchange, String json) throws IOException {
        try (exchange) {
            byte[] body = json.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, body.length);
            exchange.getResponseBody().write(body);
        }
    }
}

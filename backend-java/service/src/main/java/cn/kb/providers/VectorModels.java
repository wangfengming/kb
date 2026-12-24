package cn.kb.providers;

import cn.kb.common.HttpRetry;
import cn.kb.common.SearchSettings;
import cn.kb.common.Settings;
import cn.kb.common.SingleFlight;
import cn.kb.common.TtlCache;
import cn.kb.common.trace.LangfuseTrace;
import com.fasterxml.jackson.databind.JsonNode;
import java.net.http.HttpClient;
import java.nio.ByteBuffer;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import java.util.stream.IntStream;
import org.bouncycastle.crypto.digests.Blake2bDigest;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.client.RestClientResponseException;

@Component
public class VectorModels {
    private static final Logger LOG = LoggerFactory.getLogger(VectorModels.class);
    private final Settings settings;
    private final LangfuseTrace trace;
    private final RestClient embedding;
    private final RestClient memoryRecallEmbedding;
    private final RestClient rerank;
    private final double rerankTimeoutSeconds;
    private final HttpRetry retry;
    private final boolean cacheEnabled;
    private final SingleFlight<String, String> queryFlight;
    private final SingleFlight<String, String> memoryFlight;

    @org.springframework.beans.factory.annotation.Autowired
    public VectorModels(Settings settings, SearchSettings search, LangfuseTrace trace,
                        @Value("${MEMORY_RECALL_EMBED_TIMEOUT_MS:1500}") long memoryRecallTimeoutMs,
                        @Value("${EMBED_CACHE_TTL_S:300}") double embedCacheTtlS,
                        @Value("${EMBED_CACHE_MAX_ITEMS:256}") int embedCacheMaxItems) {
        this(settings, search, trace, memoryRecallTimeoutMs, embedCacheTtlS, embedCacheMaxItems, HttpRetry.defaults());
    }

    VectorModels(Settings settings, SearchSettings search, LangfuseTrace trace, long memoryRecallTimeoutMs) {
        this(settings, search, trace, memoryRecallTimeoutMs, 300, 256, HttpRetry.defaults());
    }

    VectorModels(Settings settings, SearchSettings search, LangfuseTrace trace, long memoryRecallTimeoutMs,
                 double embedCacheTtlS, int embedCacheMaxItems, HttpRetry retry) {
        if (memoryRecallTimeoutMs <= 0) {
            throw new IllegalArgumentException("MEMORY_RECALL_EMBED_TIMEOUT_MS 必须大于 0");
        }
        this.settings = settings;
        this.trace = trace;
        this.retry = retry;
        this.rerankTimeoutSeconds = search.rerankTimeoutSeconds();
        this.cacheEnabled = embedCacheTtlS > 0;
        // 两条调用链共用同一份容量上限和缓存，与 Python 的单一 query 缓存一致。
        var cache = new TtlCache<String, String>(embedCacheTtlS, embedCacheMaxItems);
        queryFlight = new SingleFlight<>(cache);
        memoryFlight = new SingleFlight<>(cache);
        var embeddingHttp = HttpClient.newHttpClient();
        embedding = client(embeddingHttp, Duration.ofSeconds(30));
        memoryRecallEmbedding = client(embeddingHttp, Duration.ofMillis(memoryRecallTimeoutMs));
        rerank = client(HttpClient.newHttpClient(),
            Duration.ofMillis(Math.max(1, Math.round(search.rerankTimeoutSeconds() * 1000))));
    }

    public List<String> embed(List<String> texts, String type) {
        return embed(embedding, texts, type, "embedding", true, null);
    }

    /** 取单条 query 向量；同文本走进程内缓存，并发未命中合并成一次请求。 */
    public String embedQuery(String question) {
        String normalized = question.strip();
        if (!cacheEnabled) return embed(embedding, List.of(normalized), "query", "query", true, null).get(0);
        return queryFlight.run(queryKey(normalized),
            () -> embed(embedding, List.of(normalized), "query", "query", true, null).get(0));
    }

    /** 记忆召回沿用短超时；命中缓存时立即返回，未命中不重试以免放大首轮等待。 */
    public String embedForMemoryRecall(String question) {
        String normalized = question.strip();
        if (!cacheEnabled) {
            return embed(memoryRecallEmbedding, List.of(normalized), "query", "memory_recall_embedding", false, null).get(0);
        }
        return memoryFlight.run(queryKey(normalized),
            () -> embed(memoryRecallEmbedding, List.of(normalized), "query", "memory_recall_embedding", false, null).get(0));
    }

    private List<String> embed(RestClient client, List<String> texts, String type, String operation,
                               boolean allowRetry, Long deadlineNanos) {
        try (var observation = trace.embedding("embedding")) {
            observation.input(Map.of("count", texts.size(), "text_type", type, "operation", operation));
            return embedBatchGroup(client, texts, type, operation, allowRetry, deadlineNanos);
        }
    }

    private List<String> embedBatchGroup(RestClient client, List<String> texts, String type, String operation,
                                         boolean allowRetry, Long deadlineNanos) {
        if ("stub".equals(settings.embeddingProvider())) {
            return texts.stream().map(VectorModels::stub).toList();
        }
        List<String> vectors = new ArrayList<>();
        for (int start = 0; start < texts.size(); start += 10) {
            List<String> batch = texts.subList(start, Math.min(texts.size(), start + 10));
            vectors.addAll(embedBatch(client, batch, type, operation, allowRetry, deadlineNanos));
        }
        return vectors;
    }

    private List<String> embedBatch(RestClient client, List<String> texts, String type, String operation,
                                    boolean allowRetry, Long deadlineNanos) {
        return post(client, operation, "/api/v1/services/embeddings/text-embedding/text-embedding",
            Map.of("model", settings.embeddingModel(), "input", Map.of("texts", texts),
                "parameters", Map.of("text_type", type, "dimension", Settings.EMBEDDING_DIM)),
            response -> decodeEmbeddings(response, texts.size()), allowRetry, deadlineNanos);
    }

    private String queryKey(String text) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8));
            return settings.embeddingProvider() + ":" + settings.embeddingModel() + ":" + Settings.EMBEDDING_DIM
                + ":query:" + HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException("SHA-256 不可用", error);
        }
    }

    private static List<String> decodeEmbeddings(JsonNode response, int count) {
        JsonNode items = response.path("output").path("embeddings");
        if (!items.isArray() || items.size() != count) throw new InvalidResponse("embedding 返回条数与请求不一致");
        String[] vectors = new String[count];
        for (JsonNode item : items) {
            JsonNode textIndex = item.path("text_index");
            int index = textIndex.asInt(-1);
            if (!textIndex.isIntegralNumber() || !textIndex.canConvertToInt()
                || index < 0 || index >= count || vectors[index] != null) {
                throw new InvalidResponse("embedding 返回的文本序号无效");
            }
            vectors[index] = decodeVector(item.path("embedding"));
        }
        return Arrays.asList(vectors);
    }

    private static String decodeVector(JsonNode vector) {
        if (!vector.isArray() || vector.size() != Settings.EMBEDDING_DIM) throw new InvalidResponse("embedding 维度不一致");
        double[] values = new double[Settings.EMBEDDING_DIM];
        for (int i = 0; i < values.length; i++) {
            JsonNode value = vector.get(i);
            if (!value.isNumber() || !Double.isFinite(value.asDouble())) throw new InvalidResponse("embedding 含有无效数值");
            values[i] = value.asDouble();
        }
        return normalized(values);
    }

    public record Rank(int index, double score) {}

    public List<Rank> rerank(String query, List<String> docs) {
        try (var observation = trace.span("rerank")) {
            observation.input(Map.of("query", query, "docs", docs.size()));
            long deadline = System.nanoTime() + Math.round(rerankTimeoutSeconds * 1_000_000_000L);
            var result = rank(query, docs, deadline);
            observation.output(Map.of("count", result.size()));
            return result;
        }
    }

    private List<Rank> rank(String query, List<String> docs, long deadline) {
        if ("stub".equals(settings.rerankProvider())) {
            Set<String> terms = new HashSet<>(grams(query));
            return IntStream.range(0, docs.size()).mapToObj(i -> new Rank(i, coverage(terms, docs.get(i))))
                .sorted(Comparator.comparingDouble(Rank::score).reversed()).toList();
        }
        return post(rerank, "rerank", "/api/v1/services/rerank/text-rerank/text-rerank",
            Map.of("model", settings.rerankModel(), "input", Map.of("query", query, "documents", docs),
                "parameters", Map.of("top_n", docs.size(), "return_documents", false)),
            response -> decodeRanks(response, docs.size()), true, deadline);
    }

    private static List<Rank> decodeRanks(JsonNode response, int count) {
        JsonNode results = response.path("output").path("results");
        if (!results.isArray()) throw new InvalidResponse("rerank 缺少结果列表");
        List<Rank> ranks = new ArrayList<>();
        Set<Integer> seen = new HashSet<>();
        for (JsonNode rank : results) {
            JsonNode position = rank.path("index");
            JsonNode score = rank.path("relevance_score");
            int index = position.asInt(-1);
            if (!position.isIntegralNumber() || !position.canConvertToInt()
                || index < 0 || index >= count || !seen.add(index)) {
                throw new InvalidResponse("rerank 返回的候选序号无效");
            }
            if (!score.isNumber() || !Double.isFinite(score.asDouble())) throw new InvalidResponse("rerank 分数无效");
            ranks.add(new Rank(index, score.asDouble()));
        }
        return ranks;
    }

    private static double coverage(Set<String> terms, String text) {
        if (terms.isEmpty()) return 0;
        return (double) grams(text).stream().distinct().filter(terms::contains).count() / terms.size();
    }

    private <T> T post(RestClient client, String operation, String path, Map<String, ?> body, Function<JsonNode, T> decode,
                       boolean allowRetry, Long deadlineNanos) {
        if (settings.dashscopeApiKey().isBlank()) throw new IllegalStateException("未配置 DASHSCOPE_API_KEY");
        int maxAttempts = allowRetry ? retry.attempts() : 1;
        RuntimeException last = null;
        for (int attempt = 1; attempt <= maxAttempts; attempt++) {
            long started = System.nanoTime();
            Integer status = null;
            try {
                var response = client.post().uri(path).headers(headers -> headers.setBearerAuth(settings.dashscopeApiKey()))
                    .body(body).retrieve().toEntity(JsonNode.class);
                status = response.getStatusCode().value();
                JsonNode payload = response.getBody();
                if (payload == null || payload.isNull()) throw new InvalidResponse("百炼返回空响应");
                T result = decode.apply(payload);
                long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
                if (retry.isSlow(elapsedMs)) LOG.warn("百炼请求慢 操作={} 耗时={}ms", operation, elapsedMs);
                return result;
            } catch (InvalidResponse error) {
                reportFailure(operation, started, status, error);
                throw error;
            } catch (RestClientException error) {
                if (error instanceof RestClientResponseException response) status = response.getStatusCode().value();
                reportFailure(operation, started, status, error);
                last = error;
                if (attempt >= maxAttempts || !retryable(error, status)) throw error;
                if (deadlineNanos != null && System.nanoTime() >= deadlineNanos) throw error;
                long delay = retry.delayMs(attempt, retryAfterMs(error));
                LOG.warn("百炼第 {} 次失败，{}ms 后重试 操作={}", attempt, delay, operation);
                retry.waitBeforeRetry(delay);
            }
        }
        throw last;
    }

    private static boolean retryable(RestClientException error, Integer status) {
        if (status != null) return HttpRetry.retryableStatus(status);
        return error instanceof org.springframework.web.client.ResourceAccessException
            && !HttpRetry.isTimeout(error);
    }

    private static Long retryAfterMs(RestClientException error) {
        if (error instanceof RestClientResponseException response && response.getStatusCode().value() == 429) {
            var headers = response.getResponseHeaders();
            return headers == null ? null : HttpRetry.retryAfterMs(headers.getFirst("Retry-After"));
        }
        return null;
    }

    private void reportFailure(String operation, long started, Integer status, RuntimeException error) {
        long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        String cause = error instanceof RestClientException requestError
            ? requestError.getMostSpecificCause().getClass().getSimpleName() : error.getMessage();
        LOG.warn("百炼请求失败 操作={} 耗时={}ms 类型={} 根因={} 状态码={}",
            operation, elapsedMs, error.getClass().getSimpleName(), cause, status);
        trace.current().failure(status == null ? cause : "HTTP " + status + " " + cause);
    }

    private static final class InvalidResponse extends IllegalStateException {
        InvalidResponse(String message) { super(message); }
    }

    private RestClient client(HttpClient http, Duration timeout) {
        var factory = new JdkClientHttpRequestFactory(http);
        factory.setReadTimeout(timeout);
        return RestClient.builder().requestFactory(factory).baseUrl(settings.dashscopeBaseUrl()).build();
    }

    static String stub(String text) {
        double[] vector = new double[Settings.EMBEDDING_DIM];
        for (String gram : grams(text)) {
            byte[] bytes = gram.getBytes(StandardCharsets.UTF_8);
            byte[] hash = new byte[8];
            Blake2bDigest digest = new Blake2bDigest(64);
            digest.update(bytes, 0, bytes.length);
            digest.doFinal(hash, 0);
            long value = ByteBuffer.wrap(hash).getLong();
            vector[(int) Long.remainderUnsigned(value, vector.length)] += value < 0 ? 1 : -1;
        }
        return normalized(vector);
    }

    private static List<String> grams(String text) {
        int[] points = text.codePoints().toArray();
        if (points.length < 2) return List.of(text);
        return IntStream.range(0, points.length - 1).mapToObj(i -> new String(points, i, 2)).toList();
    }

    private static String normalized(double[] vector) {
        double norm = Math.sqrt(Arrays.stream(vector).map(value -> value * value).sum());
        if (norm > 0) {
            for (int i = 0; i < vector.length; i++) vector[i] /= norm;
        }
        return Arrays.toString(vector);
    }
}

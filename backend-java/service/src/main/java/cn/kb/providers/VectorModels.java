package cn.kb.providers;

import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.common.SearchSettings;
import com.fasterxml.jackson.databind.JsonNode;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.IntStream;
import org.bouncycastle.crypto.digests.Blake2bDigest;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;

@Component
public class VectorModels {
    private final Settings settings;
    private final LangfuseTrace trace;
    private final RestClient embedding;
    private final RestClient rerank;

    public VectorModels(Settings settings, SearchSettings search, LangfuseTrace trace) {
        this.settings = settings;
        this.trace = trace;
        embedding = client(Duration.ofSeconds(30));
        rerank = client(Duration.ofMillis(Math.max(1, Math.round(search.rerankTimeoutSeconds() * 1000))));
    }

    public List<String> embed(List<String> texts, String type) {
        try (var observation = trace.embedding("embedding")) {
            observation.input(Map.of("count", texts.size(), "text_type", type));
            return embedBatchGroup(texts, type);
        }
    }

    private List<String> embedBatchGroup(List<String> texts, String type) {
        if ("stub".equals(settings.embeddingProvider())) {
            return texts.stream().map(VectorModels::stub).toList();
        }
        List<String> vectors = new ArrayList<>();
        for (int start = 0; start < texts.size(); start += 10) {
            List<String> batch = texts.subList(start, Math.min(texts.size(), start + 10));
            vectors.addAll(embedBatch(batch, type));
        }
        return vectors;
    }

    private List<String> embedBatch(List<String> texts, String type) {
        JsonNode response = post(embedding, "/api/v1/services/embeddings/text-embedding/text-embedding",
            Map.of("model", settings.embeddingModel(), "input", Map.of("texts", texts),
                "parameters", Map.of("text_type", type, "dimension", Settings.EMBEDDING_DIM)));
        List<JsonNode> items = new ArrayList<>();
        response.path("output").path("embeddings").forEach(items::add);
        items.sort(Comparator.comparingInt(item -> item.path("text_index").asInt()));
        if (items.size() != texts.size()) throw new IllegalStateException("embedding 返回条数与请求不一致");
        return items.stream().map(item -> {
            JsonNode vector = item.path("embedding");
            if (vector.size() != Settings.EMBEDDING_DIM) throw new IllegalStateException("embedding 维度不一致");
            return normalized(IntStream.range(0, vector.size()).mapToDouble(i -> vector.get(i).asDouble()).toArray());
        }).toList();
    }

    public record Rank(int index, double score) {}

    public List<Rank> rerank(String query, List<String> docs) {
        try (var observation = trace.span("rerank")) {
            observation.input(Map.of("query", query, "docs", docs.size()));
            var result = rank(query, docs);
            observation.output(Map.of("count", result.size()));
            return result;
        }
    }

    private List<Rank> rank(String query, List<String> docs) {
        if ("stub".equals(settings.rerankProvider())) {
            Set<String> terms = new HashSet<>(grams(query));
            return IntStream.range(0, docs.size()).mapToObj(i -> new Rank(i, coverage(terms, docs.get(i))))
                .sorted(Comparator.comparingDouble(Rank::score).reversed()).toList();
        }
        JsonNode response = post(rerank, "/api/v1/services/rerank/text-rerank/text-rerank",
            Map.of("model", settings.rerankModel(), "input", Map.of("query", query, "documents", docs),
                "parameters", Map.of("top_n", docs.size(), "return_documents", false)));
        List<Rank> ranks = new ArrayList<>();
        response.path("output").path("results").forEach(rank ->
            ranks.add(new Rank(rank.path("index").asInt(), rank.path("relevance_score").asDouble())));
        return ranks;
    }

    private static double coverage(Set<String> terms, String text) {
        if (terms.isEmpty()) return 0;
        return (double) grams(text).stream().distinct().filter(terms::contains).count() / terms.size();
    }

    private JsonNode post(RestClient client, String path, Map<String, ?> body) {
        if (settings.dashscopeApiKey().isBlank()) throw new IllegalStateException("未配置 DASHSCOPE_API_KEY");
        return client.post().uri(path).headers(headers -> headers.setBearerAuth(settings.dashscopeApiKey()))
            .body(body).retrieve().body(JsonNode.class);
    }

    private RestClient client(Duration timeout) {
        var factory = new JdkClientHttpRequestFactory();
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

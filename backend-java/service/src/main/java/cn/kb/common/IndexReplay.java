package cn.kb.common;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Function;
import org.springframework.http.MediaType;
import org.springframework.web.client.RestClient;

public final class IndexReplay {
    public static final int BATCH_SIZE = 500;
    private static final String MARKER = "kb_replay_generation";
    private static final MediaType NDJSON = MediaType.parseMediaType("application/x-ndjson");

    private IndexReplay() {}

    public record Entry<K>(K id, Map<String, ?> fields) {}

    public static long count(RestClient es, String path) {
        es.post().uri(path + "/_refresh").retrieve().toBodilessEntity();
        return es.get().uri(path + "/_count").retrieve().body(JsonNode.class).required("count").asLong();
    }

    public static <K> long fromPostgres(RestClient es, ObjectMapper json, String path, K start,
                                        Function<K, List<Entry<K>>> loadAfter) {
        es.put().uri(path + "/_mapping").body(Map.of("properties", Map.of(MARKER, Map.of("type", "keyword"))))
            .retrieve().toBodilessEntity();
        String generation = UUID.randomUUID().toString();
        long total = 0;
        for (List<Entry<K>> batch = loadAfter.apply(start); !batch.isEmpty(); batch = loadAfter.apply(start)) {
            write(es, json, path, batch, generation);
            start = batch.get(batch.size() - 1).id();
            total += batch.size();
        }
        // 只有全部批次写完后才清理遗留条目，失败保留供下次重试。
        es.post().uri(path + "/_refresh").retrieve().toBodilessEntity();
        var filter = Map.of("bool", Map.of("must_not", List.of(Map.of("term", Map.of(MARKER, generation)))));
        deleteMatching(es, path, filter);
        return total;
    }

    public static void deleteMatching(RestClient es, String path, Map<String, ?> query) {
        JsonNode result = es.post().uri(path + "/_delete_by_query?refresh=true&conflicts=proceed").body(Map.of("query", query))
            .retrieve().body(JsonNode.class);
        if (result == null || !result.path("failures").isEmpty() || result.path("timed_out").asBoolean()
            || result.path("version_conflicts").asLong() > 0) {
            throw new IllegalStateException("派生索引清理失败");
        }
    }

    private static void write(RestClient es, ObjectMapper json, String path, List<? extends Entry<?>> batch,
                              String generation) {
        StringBuilder body = new StringBuilder();
        for (Entry<?> entry : batch) {
            var fields = new LinkedHashMap<String, Object>(entry.fields());
            fields.put(MARKER, generation);
            encode(json, body, Map.of("index", Map.of("_id", entry.id())));
            encode(json, body, fields);
        }
        JsonNode result = es.post().uri(path + "/_bulk").contentType(NDJSON)
            .body(body.toString().getBytes(StandardCharsets.UTF_8)).retrieve().body(JsonNode.class);
        if (result == null || result.path("errors").asBoolean()) throw new IllegalStateException("派生索引批量写入失败");
    }

    private static void encode(ObjectMapper json, StringBuilder body, Map<String, ?> fields) {
        try {
            body.append(json.writeValueAsString(fields)).append('\n');
        } catch (JsonProcessingException error) {
            throw new IllegalStateException("派生索引序列化失败", error);
        }
    }
}

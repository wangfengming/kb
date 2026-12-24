package cn.kb.retrieval;

import cn.kb.common.EsClients;
import cn.kb.common.IndexReplay;
import cn.kb.common.SearchSettings;
import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.event.EventListener;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientResponseException;

@Component
public class ChunkIndex {
    private static final Logger LOG = LoggerFactory.getLogger(ChunkIndex.class);
    private static final int BULK_SIZE = 500;
    private static final String TEXT_ENCODING = "utf-8";
    private final RestClient esSearch;
    private final RestClient esWrite;
    private final RetrievalMapper chunks;
    private final String path;
    private final ObjectMapper json;
    private final SearchSettings searchSettings;
    private final LangfuseTrace trace;

    public ChunkIndex(Settings settings, ObjectMapper json, SearchSettings searchSettings, RetrievalMapper chunks, LangfuseTrace trace,
                      @org.springframework.beans.factory.annotation.Value("${ES_SEARCH_TIMEOUT_S:5}") double searchTimeoutSeconds,
                      @org.springframework.beans.factory.annotation.Value("${ES_WRITE_TIMEOUT_S:30}") double writeTimeoutSeconds) {
        esSearch = EsClients.build(settings.elasticsearchUrl(), searchTimeoutSeconds);
        esWrite = EsClients.build(settings.elasticsearchUrl(), writeTimeoutSeconds);
        path = "/" + settings.chunksIndex();
        this.json = json;
        this.searchSettings = searchSettings;
        this.trace = trace;
        this.chunks = chunks;
    }

    public record Entry(long id, String text) {}
    record StoredEntry(long id, UUID document, int version, String text) {}

    @EventListener(ApplicationReadyEvent.class)
    public synchronized void initialize() {
        try {
            ensureIndex();
            replayLegacyText();
        } catch (RuntimeException error) {
            LOG.warn("切片索引启动检查失败 类型={}", error.getClass().getSimpleName());
        }
    }

    private void replayLegacyText() {
        JsonNode mappings = esWrite.get().uri(path + "/_mapping").retrieve().body(JsonNode.class);
        JsonNode meta = mappings.path(path.substring(1)).path("mappings").path("_meta");
        if (TEXT_ENCODING.equals(meta.path("kb_bulk_encoding").asText())
            && IndexReplay.count(esWrite, path) == chunks.readyChunksCount()) return;
        long replayed = IndexReplay.fromPostgres(esWrite, json, path, 0L,
            after -> chunks.indexBatch(after, IndexReplay.BATCH_SIZE).stream().map(entry ->
                new IndexReplay.Entry<>(entry.id(), Map.of("doc_id", entry.document(), "version", entry.version(),
                    "text", entry.text()))).toList());
        var newMeta = json.createObjectNode();
        if (meta.isObject()) meta.fields().forEachRemaining(entry -> newMeta.set(entry.getKey(), entry.getValue()));
        newMeta.put("kb_bulk_encoding", TEXT_ENCODING);
        esWrite.put().uri(path + "/_mapping").body(Map.of("_meta", newMeta)).retrieve().toBodilessEntity();
        LOG.info("已用 UTF-8 重放 {} 条切片索引", replayed);
    }

    private void ensureIndex() {
        try {
            esWrite.head().uri(path).retrieve().toBodilessEntity();
        } catch (RestClientResponseException error) {
            if (error.getStatusCode().value() != 404) throw error;
            create();
        }
    }

    private void create() {
        var properties = Map.of("doc_id", Map.of("type", "keyword"), "version", Map.of("type", "long"),
            "text", Map.of("type", "text", "analyzer", "ik_max_word", "search_analyzer", "ik_smart"));
        try {
            esWrite.put().uri(path).body(Map.of("settings", Map.of("number_of_shards", 1, "number_of_replicas", 0),
                "mappings", Map.of("properties", properties))).retrieve().toBodilessEntity();
        } catch (RestClientResponseException error) {
            if (!error.getResponseBodyAsString().contains("resource_already_exists_exception")) throw error;
        }
    }

    public List<Long> search(String query, List<UUID> scope) {
        try (var observation = trace.retriever("es.search")) {
            var result = searchEs(query, scope);
            observation.output(Map.of("hits", result.size()));
            return result;
        }
    }

    private List<Long> searchEs(String query, List<UUID> scope) {
        List<?> filters = scope == null ? List.of() : List.of(Map.of("terms", Map.of("doc_id", scope)));
        var search = Map.of("size", searchSettings.keywordTopK(), "_source", false, "track_total_hits", false,
            "query", Map.of("bool", Map.of("must", List.of(Map.of("match", Map.of("text", Map.of("query", query)))),
                "filter", filters)));
        JsonNode result = post(path + "/_search", search);
        List<Long> ids = new ArrayList<>();
        result.path("hits").path("hits").forEach(hit -> ids.add(Long.parseLong(hit.path("_id").asText())));
        return ids;
    }

    public List<String> terms(String query) {
        try {
            var terms = new LinkedHashSet<String>();
            post(path + "/_analyze", Map.of("field", "text", "text", query)).path("tokens").forEach(token -> {
                String term = token.path("token").asText().strip();
                if (term.codePointCount(0, term.length()) > 1 || term.equals(query)) terms.add(term);
            });
            if (!terms.isEmpty()) return new ArrayList<>(terms);
        } catch (RuntimeException error) {
            LOG.debug("查询分词不可用 类型={}", error.getClass().getSimpleName());
        }
        return java.util.Arrays.stream(query.split("(?U)[\\s\\W_]+")).filter(term -> !term.isEmpty()).toList();
    }

    public synchronized void replace(UUID document, int version, List<Entry> entries) {
        // 锁内回表，避免删除已经清理索引后，延迟完成的任务又写回切片。
        if (!chunks.hasReadyVersion(document, version)) return;
        ensureIndex();
        for (int start = 0; start < entries.size(); start += BULK_SIZE) {
            bulk(entries.subList(start, Math.min(entries.size(), start + BULK_SIZE)).stream()
                .map(entry -> new StoredEntry(entry.id(), document, version, entry.text())).toList(), true);
        }
        IndexReplay.deleteMatching(esWrite, path, Map.of("bool", Map.of("filter", List.of(
            Map.of("term", Map.of("doc_id", document)), Map.of("range", Map.of("version", Map.of("lt", version)))))));
    }

    private void bulk(List<StoredEntry> entries, boolean waitForRefresh) {
        StringBuilder body = new StringBuilder();
        for (StoredEntry entry : entries) {
            line(body, Map.of("index", Map.of("_id", entry.id())));
            line(body, Map.of("doc_id", entry.document(), "version", entry.version(), "text", entry.text()));
        }
        JsonNode response = esWrite.post().uri(path + "/_bulk?refresh=" + (waitForRefresh ? "wait_for" : "false"))
            .contentType(MediaType.parseMediaType("application/x-ndjson"))
            .body(body.toString().getBytes(StandardCharsets.UTF_8))
            .retrieve().body(JsonNode.class);
        if (response == null || response.path("errors").asBoolean()) throw new IllegalStateException("切片索引批量写入失败");
    }

    private void line(StringBuilder buffer, Map<String, ?> value) {
        try {
            buffer.append(json.writeValueAsString(value)).append('\n');
        } catch (JsonProcessingException error) {
            throw new IllegalStateException("切片索引序列化失败", error);
        }
    }

    public synchronized void remove(UUID id) {
        IndexReplay.deleteMatching(esWrite, path, Map.of("term", Map.of("doc_id", id)));
    }

    private JsonNode post(String uri, Map<String, ?> body) {
        return esSearch.post().uri(uri).body(body).retrieve().body(JsonNode.class);
    }
}

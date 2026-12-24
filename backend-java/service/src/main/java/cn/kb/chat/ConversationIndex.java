package cn.kb.chat;

import cn.kb.common.EsClients;
import cn.kb.common.IndexReplay;
import cn.kb.common.Settings;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientResponseException;

@Component
final class ConversationIndex {
    private static final Logger LOG = LoggerFactory.getLogger(ConversationIndex.class);
    private static final Map<String, String> TEXT = Map.of("type", "text", "analyzer", "ik_max_word", "search_analyzer", "ik_smart");
    private final RestClient esSearch;
    private final RestClient esWrite;
    private final RestClient esIndex;
    private final ObjectMapper json;
    private final ConversationMapper conversations;
    private final MessageMapper messageRows;
    private final String titles;
    private final String messages;
    private final int historyCandidates;

    ConversationIndex(Settings settings, ConversationMapper conversations, MessageMapper messageRows, ObjectMapper json,
                      @Value("${KB_JAVA_CONVERSATION_INDEX:kb_java_conversations}") String titleName,
                      @Value("${KB_JAVA_MESSAGE_INDEX:kb_java_messages}") String messageName,
                      @Value("${HISTORY_SEARCH_CANDIDATES:20}") int historyCandidates,
                      @Value("${ES_SEARCH_TIMEOUT_S:5}") double searchTimeoutSeconds,
                      @Value("${ES_WRITE_TIMEOUT_S:30}") double writeTimeoutSeconds,
                      @Value("${ES_INDEX_TIMEOUT_S:2}") double indexTimeoutSeconds) {
        this.conversations = conversations;
        this.json = json;
        this.messageRows = messageRows;
        this.historyCandidates = historyCandidates;
        titles = indexPath(titleName);
        messages = indexPath(messageName);
        if (titles.equals(messages) || titles.equals("/" + settings.chunksIndex()) || messages.equals("/" + settings.chunksIndex())) {
            throw new IllegalArgumentException("Java 索引名称必须各自独立");
        }
        esSearch = EsClients.build(settings.elasticsearchUrl(), searchTimeoutSeconds);
        esWrite = EsClients.build(settings.elasticsearchUrl(), writeTimeoutSeconds);
        esIndex = EsClients.build(settings.elasticsearchUrl(), indexTimeoutSeconds);
    }

    private static String indexPath(String name) {
        if (!name.matches("kb_java_[a-z0-9_-]+")) throw new IllegalArgumentException("Java 索引名必须以 kb_java_ 开头");
        return "/" + name;
    }

    @EventListener(ApplicationReadyEvent.class)
    public synchronized void initialize() {
        quietly(this::restoreTitles);
        quietly(this::restoreMessages);
    }

    private void restoreTitles() {
        ensure(titles, Map.of("title", TEXT, "first_message", TEXT));
        if (IndexReplay.count(esWrite, titles) == conversations.countForIndex()) return;
        long restored = IndexReplay.fromPostgres(esWrite, json, titles, new UUID(0, 0),
            after -> conversations.scanIndexTitles(after, IndexReplay.BATCH_SIZE).stream().map(row ->
                new IndexReplay.Entry<>(row.id(), Map.of("title", row.title(), "first_message", row.firstMessage())))
                .toList());
        LOG.info("已从 PostgreSQL 重放 {} 条会话标题", restored);
    }

    private void restoreMessages() {
        ensure(messages, Map.of("content", TEXT, "role", Map.of("type", "keyword"),
            "message_id", Map.of("type", "long"), "conversation_id", Map.of("type", "keyword")));
        if (IndexReplay.count(esWrite, messages) == messageRows.countForIndex()) return;
        long restored = IndexReplay.fromPostgres(esWrite, json, messages, 0L,
            after -> messageRows.scanIndexMessages(after, IndexReplay.BATCH_SIZE).stream().map(row ->
                new IndexReplay.Entry<>(row.id(), messageFields(row.conversationId(), row.id(), row.role(), row.content())))
                .toList());
        LOG.info("已从 PostgreSQL 重放 {} 条会话消息", restored);
    }

    private void ensure(String path, Map<String, ?> properties) {
        try {
            esWrite.head().uri(path).retrieve().toBodilessEntity();
        } catch (RestClientResponseException error) {
            if (error.getStatusCode().value() != 404) throw error;
            esWrite.put().uri(path).body(Map.of("settings", Map.of("number_of_shards", 1, "number_of_replicas", 0),
                "mappings", Map.of("properties", properties))).retrieve().toBodilessEntity();
        }
    }

    synchronized void updateTitle(UUID id) {
        quietly(() -> conversations.indexTitle(id)
            .ifPresent(row -> esWrite.put().uri(titles + "/_doc/{id}", id).body(row).retrieve().toBodilessEntity()));
    }

    private static Map<String, ?> messageFields(UUID id, long messageId, String role, String content) {
        return Map.of("conversation_id", id, "message_id", messageId, "role", role, "content", content);
    }

    synchronized void syncMessage(UUID id, long messageId) {
        quietly(() -> messageRows.indexMessage(id, messageId)
            .ifPresent(row -> esIndex.put().uri(messages + "/_doc/{id}", messageId)
                .body(messageFields(id, messageId, row.role(), row.content())).retrieve().toBodilessEntity()));
    }

    synchronized void removeRange(UUID id, long from, long before) {
        quietly(() -> removeMessages(Map.of("bool", Map.of("filter", List.of(
            Map.of("term", Map.of("conversation_id", id)),
            Map.of("range", Map.of("message_id", Map.of("gte", from, "lt", before))))))));
    }

    synchronized void removeMessage(long id) {
        quietly(() -> esIndex.delete().uri(messages + "/_doc/{id}?refresh=true", id).retrieve().toBodilessEntity());
    }

    synchronized void removeConversation(UUID id) {
        quietly(() -> esWrite.delete().uri(titles + "/_doc/{id}?refresh=true", id).retrieve().toBodilessEntity());
        quietly(() -> removeMessages(Map.of("term", Map.of("conversation_id", id))));
    }

    private void removeMessages(Map<String, ?> query) {
        // delete-by-query 从可搜索的快照取候选。先让刚提交的索引写入可见。
        esIndex.post().uri(messages + "/_refresh").retrieve().toBodilessEntity();
        IndexReplay.deleteMatching(esIndex, messages, query);
    }

    record Matches(List<UUID> ids, Map<UUID, String> snippets) {}

    Matches search(String keyword, int limit, boolean includesContent) {
        List<UUID> ids = new ArrayList<>();
        var titleQuery = Map.of("multi_match", Map.of("query", keyword, "fields", List.of("title^3", "first_message")));
        find(titles, Map.of("size", limit, "track_total_hits", false, "_source", false, "query", titleQuery))
            .forEach(hit -> ids.add(UUID.fromString(hit.path("_id").asText())));
        Map<UUID, String> snippets = includesContent ? findSnippets(keyword, limit) : Map.of();
        snippets.keySet().stream().filter(id -> !ids.contains(id)).toList().forEach(ids::add);
        return new Matches(ids.subList(0, Math.min(ids.size(), limit)), snippets);
    }

    private Map<UUID, String> findSnippets(String keyword, int limit) {
        var highlights = Map.of("fields", Map.of("content", Map.of("fragment_size", 60, "number_of_fragments", 1,
            "pre_tags", List.of("\u0001"), "post_tags", List.of("\u0002"))));
        var body = Map.of("size", limit * 5, "track_total_hits", false, "_source", List.of("conversation_id"),
            "query", Map.of("match", Map.of("content", Map.of("query", keyword))), "highlight", highlights);
        Map<UUID, String> snippets = new LinkedHashMap<>();
        for (JsonNode hit : find(messages, body)) {
            UUID id = UUID.fromString(hit.path("_source").path("conversation_id").asText());
            snippets.putIfAbsent(id, hit.path("highlight").path("content").path(0).asText("").strip());
            if (snippets.size() == limit) break;
        }
        return snippets;
    }

    record HistoryMatches(List<Long> ids, long total) {}

    HistoryMatches history(String query, UUID id, boolean inSession, long upto) {
        if (inSession && upto <= 0) return new HistoryMatches(List.of(), 0);
        var scope = Map.of("term", Map.of("conversation_id", id));
        var filters = inSession
            ? Map.of("filter", List.of(scope, Map.of("range", Map.of("message_id", Map.of("lte", upto)))))
            : Map.of("must_not", List.of(scope));
        Map<String, Object> clauses = new LinkedHashMap<>(filters);
        clauses.put("must", List.of(Map.of("match", Map.of("content", Map.of("query", query)))));
        var body = Map.of("size", historyCandidates, "_source", false, "track_total_hits", true,
            "query", Map.of("bool", clauses));
        JsonNode response = esSearch.post().uri(messages + "/_search").body(body).retrieve().body(JsonNode.class);
        JsonNode hits = response.path("hits");
        List<Long> result = new ArrayList<>();
        hits.path("hits").forEach(hit -> result.add(Long.parseLong(hit.path("_id").asText())));
        return new HistoryMatches(result, hits.path("total").path("value").asLong());
    }

    private JsonNode find(String path, Map<String, ?> body) {
        JsonNode response = esSearch.post().uri(path + "/_search").body(body).retrieve().body(JsonNode.class);
        return response.path("hits").path("hits");
    }

    private void quietly(Runnable write) {
        try {
            write.run();
        } catch (RuntimeException error) {
            LOG.warn("会话索引写入失败 类型={}", error.getClass().getSimpleName());
        }
    }
}

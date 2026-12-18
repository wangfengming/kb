package cn.kb.chat;

import cn.kb.common.Payload;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.stream.Collectors;
import org.springframework.stereotype.Repository;

@Repository
public class ConversationRepository {
    private final ConversationMapper conversations;

    public ConversationRepository(ConversationMapper conversations) {
        this.conversations = conversations;
    }

    List<Map<String, Object>> list(int limit, String keyword, boolean includeContent) {
        return conversations.list(limit, keyword.isEmpty(), includeContent, "%" + escape(keyword) + "%")
            .stream().map(ConversationRepository::view).toList();
    }

    List<Map<String, Object>> hydrate(ConversationIndex.Matches matches) {
        if (matches.ids().isEmpty()) return List.of();
        var byId = conversations.findByIds(matches.ids()).stream()
            .collect(Collectors.toMap(ConversationMapper.Row::id, ConversationRepository::view));
        return matches.ids().stream().filter(byId::containsKey).map(id -> {
            var row = byId.get(id);
            String snippet = matches.snippets().get(id);
            if (snippet != null && !snippet.isEmpty()) row.put("snippet", snippet);
            return row;
        }).toList();
    }

    boolean ensure(UUID id) {
        return conversations.ensure(id) > 0;
    }

    Optional<String> firstQuestionIfUntitled(UUID id) {
        return conversations.firstQuestionIfUntitled(id);
    }

    boolean rename(UUID id, String title, boolean onlyUntitled) {
        return conversations.rename(id, title, onlyUntitled) > 0;
    }

    boolean delete(UUID id) {
        return conversations.delete(id) > 0;
    }

    private static String escape(String keyword) {
        return keyword.replace("/", "//").replace("%", "/%").replace("_", "/_");
    }

    private static Map<String, Object> view(ConversationMapper.Row row) {
        return Payload.of("id", row.id(), "title", row.title(), "message_count", row.messageCount(),
            "last_active_at", Payload.time(row.lastActiveAt(), false));
    }
}

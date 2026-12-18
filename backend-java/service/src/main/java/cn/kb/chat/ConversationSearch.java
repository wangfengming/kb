package cn.kb.chat;

import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

@Component
final class ConversationSearch {
    private static final Logger LOG = LoggerFactory.getLogger(ConversationSearch.class);
    private final ConversationRepository repository;
    private final ConversationIndex index;

    ConversationSearch(ConversationRepository repository, ConversationIndex index) {
        this.repository = repository;
        this.index = index;
    }

    List<Map<String, Object>> list(int count, String keyword, boolean includesContent) {
        if (!keyword.isEmpty()) {
            try {
                return repository.hydrate(index.search(keyword, count, includesContent));
            } catch (RuntimeException error) {
                LOG.warn("会话检索降级为 LIKE 类型={}", error.getClass().getSimpleName());
            }
        }
        return repository.list(count, keyword, includesContent);
    }
}

package cn.kb.memory;

import cn.kb.common.Payload;
import cn.kb.common.Settings;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class MemoryRepository {
    private final MemoryMapper memories;
    private final Settings settings;
    private final int memoryTopK;

    public MemoryRepository(MemoryMapper memories, Settings settings,
                            @org.springframework.beans.factory.annotation.Value("${MEMORY_TOP_K:6}") int memoryTopK) {
        this.memories = memories;
        this.settings = settings;
        this.memoryTopK = Math.max(1, memoryTopK);
    }

    public List<Map<String, Object>> list() {
        return memories.list().stream().map(MemoryRepository::view).toList();
    }

    @Transactional
    public Map<String, Object> create(String content, String kind, boolean pinned, String vector) {
        var created = memories.create(content, kind, pinned, vector);
        memories.prune(settings.memoryMaxItems());
        return view(created);
    }

    public Optional<Map<String, Object>> update(UUID id, MemoryPatch patch) {
        if (patch.content() == null && patch.kind() == null && patch.pinned() == null) {
            return memories.find(id).map(MemoryRepository::view);
        }
        return memories.patch(id, patch).map(MemoryRepository::view);
    }

    public boolean delete(UUID id) {
        return memories.delete(id) > 0;
    }

    public record Candidate(UUID id, String kind, String content) {}
    public record Draft(String kind, String content, UUID target, String vector) {}
    public record Extracted(int added, int updated) {}
    public record MemoryPatch(String content, String kind, Boolean pinned, String vector) {}

    public List<Candidate> similar(String vector) {
        return memories.similar(vector, memoryTopK);
    }

    @Transactional
    public Extracted extract(UUID conversation, List<Draft> drafts) {
        if (memories.lockSource(conversation).isEmpty()) return new Extracted(0, 0);
        int added = 0;
        int updated = 0;
        for (Draft draft : drafts) {
            if (draft.target() == null) added += memories.insertExtracted(conversation, draft);
            else updated += memories.updateExtracted(draft);
        }
        memories.prune(settings.memoryMaxItems());
        return new Extracted(added, updated);
    }

    private static Map<String, Object> view(MemoryMapper.Row row) {
        return Payload.of("id", row.id(), "kind", row.kind(), "content", row.content(),
            "origin", row.origin(), "is_pinned", row.isPinned(), "use_count", row.useCount(),
            "source_conversation_id", row.sourceConversationId(), "last_used_at", Payload.time(row.lastUsedAt(), false),
            "created_at", Payload.time(row.createdAt(), false), "updated_at", Payload.time(row.updatedAt(), false));
    }
}

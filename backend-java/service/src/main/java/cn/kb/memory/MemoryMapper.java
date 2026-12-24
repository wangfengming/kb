package cn.kb.memory;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface MemoryMapper {
    record Row(UUID id, String kind, String content, String origin, boolean isPinned, int useCount,
               UUID sourceConversationId, OffsetDateTime lastUsedAt, OffsetDateTime createdAt, OffsetDateTime updatedAt) {}

    List<Row> list();
    Row create(@Param("content") String content, @Param("kind") String kind,
               @Param("pinned") boolean pinned, @Param("vector") String vector);
    Optional<Row> find(@Param("id") UUID id);
    Optional<Row> patch(@Param("id") UUID id, @Param("patch") MemoryRepository.MemoryPatch patch);
    void prune(@Param("maximum") int maximum);
    int delete(@Param("id") UUID id);
    List<MemoryRepository.Candidate> similar(@Param("vector") String vector, @Param("limit") int limit);
    Optional<UUID> lockSource(@Param("id") UUID id);
    int insertExtracted(@Param("conversation") UUID conversation, @Param("draft") MemoryRepository.Draft draft);
    int updateExtracted(MemoryRepository.Draft draft);
}

package cn.kb.documents;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
interface DocumentMapper {
    record Row(UUID id, String name, String mime, long sizeBytes, String status, int progress, String error,
               Integer pageCount, int ocrPages, String embeddingModel, int embeddingDim,
               OffsetDateTime createdAt, OffsetDateTime updatedAt, String storageKey, int version) {}

    record Fixture(UUID id, String name, String contentHash) {}

    record Upload(UUID id, String name, String mime, long size, String key, String hash, String model, int dim) {}

    List<Row> list();
    List<Fixture> readyFixtures(@Param("hashes") java.util.Set<String> hashes);
    Optional<Row> find(@Param("id") UUID id);
    Optional<Row> findByHash(@Param("hash") String hash);
    List<Map<String, Object>> chunks(@Param("id") UUID id, @Param("limit") int limit, @Param("offset") int offset);
    Optional<Map<String, Object>> content(@Param("id") UUID id);
    List<DocumentRepository.Readable> findReadable(@Param("name") String name, @Param("scope") List<UUID> scope);
    List<String> readyNames(@Param("scope") List<UUID> scope);
    Optional<String> delete(@Param("id") UUID id);
    void lockRegistration();
    long countJobs();
    Row insert(Upload upload);
    Optional<Row> reprocess(@Param("id") UUID id, @Param("version") int version);
    void enqueue(@Param("id") UUID id, @Param("version") int version);
}

package cn.kb.documents;

import cn.kb.common.HttpError;
import cn.kb.common.Payload;
import cn.kb.common.Settings;
import java.io.IOException;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class DocumentRepository {
    private final DocumentMapper documents;
    private final Settings settings;
    private final DocumentStorage storage;

    public DocumentRepository(DocumentMapper documents, Settings settings, DocumentStorage storage) {
        this.documents = documents;
        this.settings = settings;
        this.storage = storage;
    }

    public record Document(UUID id, String key, int version, Map<String, Object> payload) {}
    public record Readable(UUID id, String name, String markdown) {}
    record Registered(Document document, boolean duplicate) {}

    List<Map<String, Object>> list() {
        return documents.list().stream().map(DocumentRepository::view).map(Document::payload).toList();
    }

    public List<UUID> readyFixtureIds(Map<String, String> namesByHash) {
        if (namesByHash.isEmpty()) return List.of();
        return documents.readyFixtures(namesByHash.keySet()).stream()
            .filter(row -> row.name().equals(namesByHash.get(row.contentHash())))
            .map(DocumentMapper.Fixture::id).toList();
    }

    Optional<Document> find(UUID id) {
        return documents.find(id).map(DocumentRepository::view);
    }

    List<Map<String, Object>> chunks(UUID id, int limit, int offset) {
        return documents.chunks(id, limit, offset);
    }

    Optional<Map<String, Object>> content(UUID id) {
        return documents.content(id);
    }

    public Optional<Readable> findReadable(String name, List<UUID> scope) {
        if (scope != null && scope.isEmpty()) return Optional.empty();
        var matches = documents.findReadable(name, scope);
        return matches.stream().findFirst().filter(first ->
            matches.size() == 1 || name.equalsIgnoreCase(first.name()));
    }

    public List<String> readyNames(List<UUID> scope) {
        if (scope != null && scope.isEmpty()) return List.of();
        return documents.readyNames(scope);
    }

    Optional<String> delete(UUID id) {
        return documents.delete(id);
    }

    @Transactional(rollbackFor = IOException.class)
    public Registered register(DocumentStorage.Staged staged) throws IOException {
        // 与任务计数放在一个事务里，避免并发上传绕过背压。
        documents.lockRegistration();
        var previous = documents.findByHash(staged.hash());
        if (previous.isPresent()) {
            var row = previous.get();
            Document document = view(row);
            if ("failed".equals(row.status()) || "pending".equals(row.status())) {
                return new Registered(reprocess(document).orElseThrow(), true);
            }
            return new Registered(document, true);
        }
        if (documents.countJobs() >= 50) {
            throw new HttpError(429, "解析队列已满，请稍后再传");
        }
        String key = staged.hash() + "-" + UUID.randomUUID().toString().replace("-", "") + staged.suffix();
        Document document = insert(staged, key);
        storage.save(staged, key);
        return new Registered(document, false);
    }

    private Document insert(DocumentStorage.Staged staged, String key) {
        var upload = new DocumentMapper.Upload(UUID.randomUUID(), staged.name(), staged.mime(), staged.size(),
            key, staged.hash(), settings.embeddingModel(), Settings.EMBEDDING_DIM);
        var row = documents.insert(upload);
        documents.enqueue(row.id(), row.version());
        return view(row);
    }

    @Transactional
    public Optional<Document> reprocess(Document current) {
        var updated = documents.reprocess(current.id(), current.version());
        updated.ifPresent(row -> documents.enqueue(row.id(), row.version()));
        return updated.map(DocumentRepository::view).or(() -> find(current.id()));
    }

    private static Document view(DocumentMapper.Row row) {
        Map<String, Object> payload = Payload.of("id", row.id(), "name", row.name(), "mime", row.mime(),
            "size_bytes", row.sizeBytes(), "status", row.status(), "progress", row.progress(),
            "error", row.error(), "page_count", row.pageCount(), "ocr_pages", row.ocrPages(),
            "embedding_model", row.embeddingModel(), "embedding_dim", row.embeddingDim(),
            "created_at", Payload.time(row.createdAt(), true), "updated_at", Payload.time(row.updatedAt(), true));
        return new Document(row.id(), row.storageKey(), row.version(), payload);
    }
}

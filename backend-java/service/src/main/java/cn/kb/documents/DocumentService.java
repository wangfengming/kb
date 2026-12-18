package cn.kb.documents;

import cn.kb.common.HttpError;
import cn.kb.common.Payload;
import cn.kb.retrieval.ChunkIndex;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

@Service
public class DocumentService {
    private static final Logger LOG = LoggerFactory.getLogger(DocumentService.class);
    private final DocumentRepository documents;
    private final DocumentStorage storage;
    private final DocumentParser parser;
    private final ChunkIndex index;

    public DocumentService(DocumentRepository documents, DocumentStorage storage,
                           DocumentParser parser, ChunkIndex index) {
        this.documents = documents;
        this.storage = storage;
        this.parser = parser;
        this.index = index;
    }

    record Original(Path path, String name, String mime) {}

    DocumentRepository.Document find(UUID id) {
        return documents.find(id).orElseThrow(DocumentService::missing);
    }

    Map<String, Object> upload(MultipartFile file) throws IOException {
        try (var staged = storage.stage(file)) {
            parser.checkPages(staged.path(), staged.suffix());
            var registered = documents.register(staged);
            return Map.of("document", registered.document().payload(), "duplicate", registered.duplicate());
        }
    }

    Map<String, Object> reprocess(UUID id) {
        return documents.reprocess(find(id)).orElseThrow(DocumentService::missing).payload();
    }

    Original original(UUID id) {
        var document = find(id);
        Path path = storage.path(document.key());
        if (!Files.isRegularFile(path)) throw new HttpError(404, "原始文件已丢失，请重新上传");
        return new Original(path, (String) document.payload().get("name"), (String) document.payload().get("mime"));
    }

    void delete(UUID id) {
        String key = documents.delete(id).orElseThrow(DocumentService::missing);
        try {
            Files.deleteIfExists(storage.path(key));
        } catch (IOException | RuntimeException error) {
            LOG.warn("清理文档原件失败 id={} 类型={}", id, error.getClass().getSimpleName());
        }
        try {
            index.remove(id);
        } catch (RuntimeException error) {
            LOG.warn("清理文档索引失败 id={} 类型={}", id, error.getClass().getSimpleName());
        }
    }

    static HttpError missing() {
        return new HttpError(404, "文档不存在");
    }
}

package cn.kb.documents;

import cn.kb.common.Inputs;
import cn.kb.common.Payload;
import java.io.IOException;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import org.springframework.core.io.FileSystemResource;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;

@RestController
@RequestMapping("/api/documents")
public class DocumentApi {
    private static final Map<String, String> INLINE = Map.of(
        ".pdf", "application/pdf", ".txt", "text/plain;charset=utf-8", ".md", "text/plain;charset=utf-8",
        ".markdown", "text/plain;charset=utf-8", ".csv", "text/plain;charset=utf-8");
    private final DocumentRepository documents;
    private final DocumentService service;

    public DocumentApi(DocumentRepository documents, DocumentService service) {
        this.documents = documents;
        this.service = service;
    }

    @GetMapping
    List<Map<String, Object>> list() {
        return documents.list();
    }

    @GetMapping("/{id}")
    Map<String, Object> get(@PathVariable String id) {
        return service.find(Payload.uuid(id)).payload();
    }

    @GetMapping("/{id}/file")
    ResponseEntity<FileSystemResource> file(@PathVariable String id) throws IOException {
        var original = service.original(Payload.uuid(id));
        String inline = INLINE.get(DocumentStorage.extension(original.path().getFileName().toString()));
        String media = inline == null ? original.mime() : inline;
        String name = URLEncoder.encode(original.name(), StandardCharsets.UTF_8).replace("+", "%20");
        String filename = name.equals(original.name()) ? "filename=\"" + name + "\"" : "filename*=utf-8''" + name;
        FileSystemResource resource = new FileSystemResource(original.path());
        return ResponseEntity.ok().header("Content-Disposition", (inline == null ? "attachment; " : "inline; ") + filename)
            .header("X-Content-Type-Options", "nosniff")
            .contentType(media == null || media.isBlank() ? MediaType.APPLICATION_OCTET_STREAM : MediaType.parseMediaType(media))
            .lastModified(resource.lastModified()).body(resource);
    }

    @PostMapping
    @ResponseStatus(HttpStatus.ACCEPTED)
    Map<String, Object> upload(@RequestPart("file") MultipartFile file) throws IOException {
        return service.upload(file);
    }

    @PostMapping("/{id}/reprocess")
    @ResponseStatus(HttpStatus.ACCEPTED)
    Map<String, Object> reprocess(@PathVariable String id) {
        return Map.of("document", service.reprocess(Payload.uuid(id)));
    }

    @DeleteMapping("/{id}")
    @ResponseStatus(HttpStatus.NO_CONTENT)
    void delete(@PathVariable String id) {
        service.delete(Payload.uuid(id));
    }

    @GetMapping("/{id}/chunks")
    List<Map<String, Object>> chunks(@PathVariable String id, @RequestParam(required = false) String limit,
                                    @RequestParam(required = false) String offset) {
        int count = limit == null ? 20 : (int) Math.min(100, Inputs.number("query", "limit", limit, 0, Long.MAX_VALUE));
        int start = offset == null ? 0 : (int) Inputs.number("query", "offset", offset, 0, Integer.MAX_VALUE);
        return documents.chunks(Payload.uuid(id), count, start);
    }

    @GetMapping("/{id}/content")
    Map<String, Object> content(@PathVariable String id) {
        return documents.content(Payload.uuid(id)).orElseThrow(DocumentService::missing);
    }
}

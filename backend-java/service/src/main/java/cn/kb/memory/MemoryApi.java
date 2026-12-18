package cn.kb.memory;

import cn.kb.common.HttpError;
import cn.kb.common.Inputs;
import cn.kb.common.Payload;
import cn.kb.providers.VectorModels;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/memories")
public class MemoryApi {
    private final MemoryRepository memories;
    private final VectorModels vectors;

    public MemoryApi(MemoryRepository memories, VectorModels vectors) {
        this.memories = memories;
        this.vectors = vectors;
    }

    @GetMapping
    List<Map<String, Object>> list() {
        return memories.list();
    }

    @PostMapping
    @ResponseStatus(HttpStatus.CREATED)
    Map<String, Object> create(@RequestBody JsonNode body) {
        Inputs.requireObject(body);
        String content = normalize(Inputs.text(body, "content", null, 1, 200));
        String kind = body.has("kind") ? kind(body) : "preference";
        boolean pinned = Inputs.bool(body, "is_pinned", false);
        return memories.create(content, kind, pinned, vector(content));
    }

    @PatchMapping("/{id}")
    Map<String, Object> update(@PathVariable String id, @RequestBody JsonNode body) {
        Inputs.requireObject(body);
        String content = Inputs.supplied(body, "content") ? normalize(Inputs.text(body, "content", null, 1, 200)) : null;
        String kind = Inputs.supplied(body, "kind") ? kind(body) : null;
        Boolean pinned = Inputs.supplied(body, "is_pinned") ? Inputs.bool(body, "is_pinned", null) : null;
        var patch = new MemoryRepository.MemoryPatch(content, kind, pinned, content == null ? null : vector(content));
        return memories.update(Payload.uuid(id), patch).orElseThrow(MemoryApi::missing);
    }

    @DeleteMapping("/{id}")
    @ResponseStatus(HttpStatus.NO_CONTENT)
    void delete(@PathVariable String id) {
        if (!memories.delete(Payload.uuid(id))) throw missing();
    }

    private String kind(JsonNode body) {
        return Inputs.option("body", "kind", body.get("kind"), "profile", "preference", "context");
    }

    private String vector(String content) {
        try {
            return vectors.embed(List.of(content), "document").get(0);
        } catch (RuntimeException error) {
            throw new HttpError(503, "向量服务不可用，暂时无法保存记忆");
        }
    }

    private static String normalize(String content) {
        String text = content.replaceAll("(?U)\\s+", " ").strip().replaceAll("^[\"'“”「」]+|[\"'“”「」]+$", "");
        int length = text.codePointCount(0, text.length());
        if (length < 4 || length > 120 || text.endsWith("?") || text.endsWith("？")) {
            throw new HttpError(400, "记忆内容需在 4-120 字之间，且不能是问句");
        }
        return text;
    }

    private static HttpError missing() {
        return new HttpError(404, "记忆不存在");
    }
}

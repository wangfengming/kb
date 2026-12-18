package cn.kb.chat;

import cn.kb.common.HttpError;
import cn.kb.common.Inputs;
import cn.kb.common.Payload;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.Map;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;

@RestController
@RequestMapping("/api")
public class ChatApi {
    private final ConversationRepository conversations;
    private final MessageRepository messages;
    private final ChatUsage usage;
    private final ChatService chat;
    private final ConversationIndex index;
    private final ConversationSearch search;

    public ChatApi(ConversationRepository conversations, MessageRepository messages, ChatUsage usage, ChatService chat,
                   ConversationIndex index, ConversationSearch search) {
        this.conversations = conversations;
        this.messages = messages;
        this.usage = usage;
        this.chat = chat;
        this.index = index;
        this.search = search;
    }

    @PostMapping("/chat")
    ResponseEntity<StreamingResponseBody> chat(@RequestBody JsonNode body) {
        ChatInput input = ChatInput.parse(body);
        chat.check(input);
        return ResponseEntity.ok().header("X-Accel-Buffering", "no").cacheControl(CacheControl.noCache())
            .contentType(MediaType.TEXT_EVENT_STREAM).body(output -> chat.stream(input, output));
    }

    @GetMapping("/conversations")
    List<Map<String, Object>> conversations(@RequestParam(required = false) String limit,
        @RequestParam(required = false) String q, @RequestParam(required = false) String scope) {
        String keyword = q == null ? "" : Inputs.length("query", "q", q, q, 0, 100).strip();
        String range = scope == null ? "title" : Inputs.option("query", "scope", scope, "title", "title_and_content");
        return search.list(count(limit), keyword, "title_and_content".equals(range));
    }

    @PatchMapping("/conversations/{id}")
    Map<String, Boolean> rename(@PathVariable String id, @RequestBody JsonNode body) {
        Inputs.requireObject(body);
        String title = Inputs.text(body, "title", null, 1, 80, true);
        if (!conversations.rename(Payload.uuid(id), title, false)) throw missing();
        index.updateTitle(Payload.uuid(id));
        return Map.of("ok", true);
    }

    @DeleteMapping("/conversations/{id}")
    @ResponseStatus(HttpStatus.NO_CONTENT)
    void delete(@PathVariable String id) {
        if (!conversations.delete(Payload.uuid(id))) throw missing();
        index.removeConversation(Payload.uuid(id));
    }

    @GetMapping("/conversations/{id}/messages")
    Map<String, Object> messages(@PathVariable String id, @RequestParam(required = false) String limit,
                                  @RequestParam(required = false) String before) {
        Long cursor = before == null ? null : Inputs.number("query", "before", before, 1, Long.MAX_VALUE);
        return messages.page(Payload.uuid(id), count(limit), cursor);
    }

    @GetMapping("/conversations/{id}/usage")
    Map<String, Object> usage(@PathVariable String id) {
        return usage.snapshot(Payload.uuid(id));
    }

    private static int count(String limit) {
        return limit == null ? 50 : (int) Inputs.number("query", "limit", limit, 1, 200);
    }

    private static HttpError missing() {
        return new HttpError(404, "会话不存在");
    }
}

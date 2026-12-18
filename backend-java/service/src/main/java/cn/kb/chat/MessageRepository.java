package cn.kb.chat;

import cn.kb.common.HttpError;
import cn.kb.common.Payload;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class MessageRepository {
    private final MessageMapper messages;
    private final ConversationMapper conversations;
    private final ChatUsageMapper usage;
    private final ObjectMapper json;

    public MessageRepository(MessageMapper messages, ConversationMapper conversations, ChatUsageMapper usage, ObjectMapper json) {
        this.messages = messages;
        this.conversations = conversations;
        this.usage = usage;
        this.json = json;
    }

    record StoredReply(UUID conversation, String text, String route, String reason, double confidence,
                       List<Map<String, Object>> sources, Map<String, Object> trace, Map<String, Object> timing,
                       ChatUsage.Tokens usage, boolean stopped) {}

    record Partial(long id, String text, String route, JsonNode sources, JsonNode trace, long questionId, String question) {}
    record Continuation(String suffix, Map<String, Object> trace, ChatUsage.Tokens usage, int elapsedMs, boolean finished) {}

    Map<String, Object> page(UUID id, int count, Long before) {
        var rows = new ArrayList<>(messages.page(id, count, upperBound(before)));
        Collections.reverse(rows);
        return Map.of("messages", rows.stream().map(this::view).toList(), "has_more", rows.size() == count);
    }

    List<Map<String, Object>> history(UUID id, Long before) {
        return messages.history(id, upperBound(before));
    }

    long addUser(UUID id, String text) {
        return messages.insertUser(id, text);
    }

    void updateRewritten(UUID id, long messageId, String question) {
        messages.updateRewritten(id, messageId, question);
    }

    Optional<Long> lastUser(UUID id) {
        return messages.lastUser(id);
    }

    Optional<Long> lastAnswer(UUID id) {
        return messages.lastAnswer(id);
    }

    @Transactional
    public long edit(UUID id, long target, String text) {
        lock(id);
        if (lastUser(id).filter(value -> value == target).isEmpty()) {
            throw new HttpError(400, "会话已更新，请刷新后重试");
        }
        messages.deleteFrom(id, target);
        return addUser(id, text);
    }

    @Transactional
    public long answer(StoredReply reply, Long superseded) {
        lock(reply.conversation());
        var answer = new MessageMapper.Answer(reply, encode(reply.sources()), encode(reply.trace()),
            encode(reply.timing()), encode(reply.usage().payload()));
        long messageId = messages.insertAnswer(answer);
        if (superseded != null && !reply.stopped()) {
            messages.deleteMessage(reply.conversation(), superseded);
        }
        accumulate(reply.conversation(), reply.usage());
        return messageId;
    }

    Optional<Partial> partial(UUID id, long message) {
        return messages.partial(id, message).map(row -> new Partial(row.id(), row.content(), row.route(),
            decode(row.sources()), decode(row.trace()), row.questionId(), row.question()));
    }

    @Transactional
    public boolean append(UUID id, Partial original, Continuation continuation) {
        lock(id);
        boolean changed = messages.append(id, original, continuation, encode(continuation.trace())) > 0;
        if (changed) accumulate(id, continuation.usage());
        return changed;
    }

    void accumulate(UUID id, ChatUsage.Tokens tokens) {
        if (tokens.input() != 0 || tokens.output() != 0) usage.accumulate(id, tokens);
    }

    private void lock(UUID id) {
        conversations.lock(id).orElseThrow(() -> new HttpError(404, "会话不存在"));
    }

    static long upperBound(Long before) {
        return before == null ? Long.MAX_VALUE : before;
    }

    private Map<String, Object> view(MessageMapper.Row row) {
        return Payload.of("id", row.id(), "role", row.role(), "content", row.content(), "route", row.route(),
            "sources", decode(row.sources()), "trace", decode(row.trace()), "latency_ms", decode(row.latencyMs()),
            "stopped", row.stopped(), "created_at", Payload.time(row.createdAt(), false));
    }

    private JsonNode decode(String value) {
        try {
            return value == null ? null : json.readTree(value);
        } catch (JsonProcessingException error) {
            throw new IllegalStateException("消息 JSON 无法读取", error);
        }
    }

    private String encode(Object value) {
        try {
            return json.writeValueAsString(value);
        } catch (JsonProcessingException error) {
            throw new IllegalStateException("消息 JSON 无法写入", error);
        }
    }
}

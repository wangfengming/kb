package cn.kb.chat;

import cn.kb.common.Payload;
import cn.kb.common.trace.LangfuseTrace;
import io.opentelemetry.context.Context;
import cn.kb.memory.MemoryRepository;
import cn.kb.providers.VectorModels;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.task.AsyncTaskExecutor;
import org.springframework.core.task.TaskRejectedException;
import org.springframework.stereotype.Component;

@Component
final class MemoryExtraction {
    private static final Logger LOG = LoggerFactory.getLogger(MemoryExtraction.class);
    private static final Map<String, String> LABELS = Map.of("profile", "画像", "preference", "偏好", "context", "背景");
    private final MemoryRepository memories;
    private final MessageRepository messages;
    private final VectorModels vectors;
    private final ChatModel model;
    private final ObjectMapper json;
    private final AsyncTaskExecutor executor;
    private final String classifier;
    private final boolean enabled;
    private final LangfuseTrace trace;

    MemoryExtraction(MemoryRepository memories, MessageRepository messages, VectorModels vectors, ChatModel model,
                     ObjectMapper json, LangfuseTrace trace, @Qualifier(ChatExecutorConfig.CHAT_BACKGROUND_EXECUTOR) AsyncTaskExecutor executor,
                     @Value("${LLM_CLASSIFIER_MODEL:deepseek-flash}") String classifier,
                     @Value("${MEMORY_ENABLED:true}") boolean enabled) {
        this.memories = memories;
        this.messages = messages;
        this.vectors = vectors;
        this.model = model;
        this.json = json;
        this.executor = executor;
        this.classifier = classifier;
        this.enabled = enabled;
        this.trace = trace;
    }

    void start(ChatTurn turn, List<Map<String, Object>> history) {
        if (!enabled || model.stub() || !turn.decision.memoryCandidate() || turn.input.regenerate()) return;
        try {
            Context parent = Context.current();
            turn.memoryTask = CompletableFuture.supplyAsync(() -> {
                try (var scope = parent.makeCurrent(); var observation = trace.span("memory.remember")) {
                    String result = remember(turn.id, turn.input.message(), history);
                    observation.output(result);
                    return result;
                }
            }, executor);
        } catch (TaskRejectedException error) {
            LOG.warn("记忆抽取未调度 id={}", turn.id);
        }
    }

    private String remember(UUID id, String question, List<Map<String, Object>> history) {
        try {
            var existing = similar(question);
            String prior = ChatIntent.stringifyHistory(history.stream().filter(row -> "user".equals(row.get("role"))).toList());
            String input = Prompts.get("memory-extract-input").replace("{existing}", describe(existing))
                .replace("{context}", prior.isEmpty() ? "（无）" : Prompts.clip(prior, 900))
                .replace("{question}", Prompts.clip(question, 1500));
            var extracted = classify(id, "memory-extract", input, "memories");
            var drafts = drafts(extracted, existing);
            return persist(id, allowed(id, drafts));
        } catch (Exception error) {
            LOG.warn("长期记忆抽取失败 id={} 原因={}", id, error instanceof ChatModel.Failure ? error.getMessage() : error.getClass().getSimpleName());
            return "整理失败，本轮不记录";
        }
    }

    private List<MemoryRepository.Candidate> similar(String question) {
        try {
            return memories.similar(vectors.embed(List.of(question.strip()), "query").get(0));
        } catch (RuntimeException error) {
            LOG.warn("相似记忆读取失败 类型={}", error.getClass().getSimpleName());
            return List.of();
        }
    }

    private static String describe(List<MemoryRepository.Candidate> existing) {
        if (existing.isEmpty()) return "（暂无）";
        return existing.stream().map(item -> "- id=" + item.id() + " [" + LABELS.get(item.kind()) + "] "
            + ChatMemory.neutral(item.content())).collect(Collectors.joining("\n"));
    }

    private JsonNode classify(UUID id, String prompt, String input, String field) throws java.io.IOException {
        String name = "memory-guard".equals(prompt) ? "memory.guard" : "memory.extract";
        try (var observation = trace.span(name)) {
            var completion = model.complete(List.of(ChatIntent.message("system", Prompts.get(prompt)),
                ChatIntent.message("user", input)), 400, classifier, true, 30);
            messages.accumulate(id, completion.usage());
            JsonNode items = json.readTree(completion.content()).path(field);
            if (!items.isArray()) throw new ChatModel.Failure("记忆模型返回的 " + field + " 不是数组");
            observation.output(Map.of("count", items.size()));
            return items;
        }
    }

    private List<MemoryRepository.Draft> drafts(JsonNode items, List<MemoryRepository.Candidate> existing) {
        var known = existing.stream().map(MemoryRepository.Candidate::id).collect(Collectors.toSet());
        var drafts = new ArrayList<MemoryRepository.Draft>();
        var seen = new HashSet<String>();
        for (JsonNode item : items) {
            String kind = item.path("kind").asText("").strip().toLowerCase(java.util.Locale.ROOT);
            String text = normalize(item.path("content").asText(""));
            if (text == null || !LABELS.containsKey(kind) || !seen.add(text)) continue;
            UUID target = Payload.uuid(item.path("replace_id").asText(""));
            drafts.add(new MemoryRepository.Draft(kind, text, target != null && known.contains(target) ? target : null, null));
            if (drafts.size() == 3) break;
        }
        return drafts;
    }

    static String normalize(String content) {
        String text = content.replaceAll("(?U)\\s+", " ").strip().replaceAll("^[\"'“”「」]+|[\"'“”「」]+$", "");
        int length = text.codePointCount(0, text.length());
        return length < 4 || length > 120 || text.endsWith("?") || text.endsWith("？") ? null : text;
    }

    private List<MemoryRepository.Draft> allowed(UUID id, List<MemoryRepository.Draft> drafts) throws java.io.IOException {
        if (drafts.isEmpty()) return drafts;
        StringBuilder numbered = new StringBuilder();
        for (int i = 0; i < drafts.size(); i++) {
            var draft = drafts.get(i);
            numbered.append(i).append(". [").append(draft.kind()).append("] ").append(draft.content()).append('\n');
        }
        String input = Prompts.get("memory-guard-input").replace("{drafts}", numbered);
        var verdicts = new HashMap<Integer, Boolean>();
        for (JsonNode item : classify(id, "memory-guard", input, "judgements")) {
            if (item.path("index").isIntegralNumber()) {
                verdicts.merge(item.path("index").asInt(), "fact".equals(item.path("label").asText()), Boolean::logicalAnd);
            }
        }
        return java.util.stream.IntStream.range(0, drafts.size()).filter(i -> verdicts.getOrDefault(i, false))
            .mapToObj(drafts::get).toList();
    }

    private String persist(UUID id, List<MemoryRepository.Draft> drafts) {
        if (drafts.isEmpty()) return "没有值得长期保留的信息";
        List<String> embedded = embed(drafts);
        var values = java.util.stream.IntStream.range(0, drafts.size()).mapToObj(i ->
            new MemoryRepository.Draft(drafts.get(i).kind(), drafts.get(i).content(), drafts.get(i).target(), embedded.get(i))).toList();
        var written = memories.extract(id, values);
        return "新增 " + written.added() + " 条，更新 " + written.updated() + " 条";
    }

    private List<String> embed(List<MemoryRepository.Draft> drafts) {
        try {
            return vectors.embed(drafts.stream().map(MemoryRepository.Draft::content).toList(), "document");
        } catch (RuntimeException error) {
            LOG.warn("记忆向量不可用 类型={}", error.getClass().getSimpleName());
            return java.util.Collections.nCopies(drafts.size(), null);
        }
    }
}

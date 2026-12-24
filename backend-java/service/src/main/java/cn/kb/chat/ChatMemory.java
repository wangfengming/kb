package cn.kb.chat;

import cn.kb.providers.VectorModels;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

@Component
public class ChatMemory {
    private static final Logger LOG = LoggerFactory.getLogger(ChatMemory.class);
    private static final Map<String, String> LABELS = Map.of("profile", "画像", "preference", "偏好", "context", "背景");
    private final ChatMemoryMapper memories;
    private final ConversationMapper conversations;
    private final VectorModels models;
    private final boolean enabled;
    private final int topK;
    private final TransactionTemplate transaction;

    public ChatMemory(ChatMemoryMapper memories, ConversationMapper conversations, VectorModels models,
                      TransactionTemplate transaction, @Value("${MEMORY_ENABLED:true}") boolean enabled,
                      @Value("${MEMORY_TOP_K:6}") int topK) {
        this.memories = memories;
        this.conversations = conversations;
        this.models = models;
        this.enabled = enabled;
        this.topK = Math.max(1, topK);
        this.transaction = transaction;
    }

    record Recall(int count, String prompt) {}

    public Recall touch(UUID id, String question) {
        if (!enabled) return new Recall(-1, "");
        List<UUID> ids = memories.recall(embed(question), topK);
        return transaction.execute(status -> record(id, ids));
    }

    private Recall record(UUID id, List<UUID> ids) {
        conversations.lock(id);
        if (!ids.isEmpty()) memories.touch(ids);
        memories.remember(id, ids);
        return new Recall(ids.size(), render(id));
    }

    private String embed(String question) {
        try {
            return models.embedForMemoryRecall(question.strip());
        } catch (RuntimeException error) {
            LOG.warn("记忆向量不可用 类型={}", error.getClass().getSimpleName());
            return null;
        }
    }

    String render(UUID id) {
        var rows = memories.list(id);
        if (rows.isEmpty()) return "";
        String identities = rows.stream().filter(row -> "profile".equals(row.kind()))
            .map(row -> "- " + neutral(row.content())).collect(Collectors.joining("\n"));
        String others = rows.stream().filter(row -> !"profile".equals(row.kind())).map(row ->
            "- [" + LABELS.get(row.kind()) + "] " + neutral(row.content())).collect(Collectors.joining("\n"));
        return Prompts.get("memory-preamble")
            + (identities.isEmpty() ? "" : identities(identities))
            + (identities.isEmpty() || others.isEmpty() ? "" : "\n\n")
            + (others.isEmpty() ? "" : others(others)) + "\n[/用户记忆]";
    }

    private static String identities(String rows) {
        return "## 当前用户身份\n" + Prompts.get("memory-identity") + "\n" + rows
            + "\n身份里包含姓名、账号等可定位本人的信息时，用户用「我」询问个人记录就直接用它检索，"
            + "不要反问用户是谁。\n不要把\"记忆\"这个词说出来，直接当作已知身份使用。";
    }

    private static String others(String rows) {
        return "## 关于用户的其他长期记忆\n" + rows
            + "\n这些只用来调整表达方式和默认假设，不是文档事实依据；与当前问题无关就忽略，"
            + "不要声称自己\"记得\"，也不要提及记忆本身。";
    }

    static String neutral(String value) {
        return value.replace("[用户记忆", "［用户记忆").replace("[/用户记忆", "［/用户记忆")
            .replace("[会话检查点", "［会话检查点").replace("<历史摘要", "＜历史摘要").replace("</历史摘要", "＜/历史摘要");
    }
}

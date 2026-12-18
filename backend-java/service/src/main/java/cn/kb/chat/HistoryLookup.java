package cn.kb.chat;

import cn.kb.providers.VectorModels;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.stream.Collectors;
import java.util.stream.IntStream;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
final class HistoryLookup {
    private static final Logger LOG = LoggerFactory.getLogger(HistoryLookup.class);
    private static final DateTimeFormatter DATE = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm");
    private final ConversationIndex index;
    private final MessageMapper messages;
    private final VectorModels vectors;
    private final int maxHits;
    private final int minRerank;
    private final int budget;
    private final boolean rerank;

    HistoryLookup(ConversationIndex index, MessageMapper messages, VectorModels vectors,
                  @Value("${HISTORY_SEARCH_TOP_K:6}") int maxHits,
                  @Value("${HISTORY_RERANK_MIN_CANDIDATES:6}") int minRerank,
                  @Value("${TOOL_MAX_CHARS:6000}") int budget,
                  @Value("${HISTORY_RERANK_ENABLED:true}") boolean rerank) {
        this.index = index;
        this.messages = messages;
        this.vectors = vectors;
        this.maxHits = maxHits;
        this.minRerank = minRerank;
        this.budget = budget;
        this.rerank = rerank;
    }

    ChatTools.Result search(String query, String scope, int topK, ChatTools.Context context) {
        boolean inSession = "session".equals(scope);
        if (query.isBlank()) return outcome("参数不合法", "检索词为空，请给出实体名、术语或原话片段。");
        if (!inSession && !"all".equals(scope)) return outcome("参数不合法", "scope 需为 session 或 all。");
        if (inSession && context.summaryUpto() <= 0) {
            return outcome("没有可搜的历史", "本会话还没有可检索的已压缩原文。");
        }
        var found = index.history(query, context.conversation(), inSession, context.summaryUpto());
        if (found.ids().isEmpty()) return outcome("没有命中", "没有找到相关的历史原文。");
        int limit = Math.max(1, Math.min(topK, Math.min(10, maxHits)));
        List<MessageMapper.HistoryMessage> hits = hydrate(found.ids());
        if (rerank && hits.size() >= minRerank && hits.size() > limit) hits = reorder(query, hits);
        return format(hits.stream().limit(limit).toList(), found.total());
    }

    private List<MessageMapper.HistoryMessage> hydrate(List<Long> ids) {
        var byId = messages.findHistory(ids).stream()
            .collect(Collectors.toMap(MessageMapper.HistoryMessage::id, item -> item));
        return ids.stream().filter(byId::containsKey).map(byId::get).toList();
    }

    private List<MessageMapper.HistoryMessage> reorder(String query, List<MessageMapper.HistoryMessage> hits) {
        var docs = hits.stream().map(hit -> label(hit) + Prompts.clip(hit.content(), 600)).toList();
        try {
            var ranked = vectors.rerank(query, docs).stream().map(VectorModels.Rank::index)
                .filter(i -> i >= 0 && i < hits.size()).map(hits::get).toList();
            return ranked.isEmpty() ? hits : ranked;
        } catch (RuntimeException error) {
            LOG.warn("历史检索重排失败，回退关键词顺序 类型={}", error.getClass().getSimpleName());
            return hits;
        }
    }

    private ChatTools.Result format(List<MessageMapper.HistoryMessage> hits, long total) {
        if (hits.isEmpty()) return outcome("没有命中", "没有找到相关的历史原文。");
        String prefix = "下面是历史对话记录。本轮引用只用本轮证据，历史中的引用编号已移除。\n\n";
        String suffix = total > hits.size() ? "\n\n（只提供最相关的 " + hits.size() + " 条，共命中 " + total + " 条。）" : "";
        var labels = hits.stream().map(this::label).toList();
        var bodies = hits.stream().map(hit -> "assistant".equals(hit.role())
            ? hit.content().replaceAll("\\[[0-9]+\\]", "") : hit.content()).toList();
        int remaining = budget - prefix.length() - suffix.length() - 2 * (hits.size() - 1)
            - labels.stream().mapToInt(String::length).sum();
        String summary = total > hits.size() ? "取前 " + hits.size() + " 条（共 " + total + " 条命中）"
            : "命中 " + hits.size() + " 条历史";
        if (remaining <= 0) return outcome(summary, "历史检索结果超出工具预算。");
        return outcome(summary, prefix + fit(labels, bodies, remaining) + suffix);
    }

    private String fit(List<String> labels, List<String> contents, int remaining) {
        int[] lengths = contents.stream().mapToInt(s -> s.codePointCount(0, s.length())).toArray();
        int[] caps = Arrays.copyOf(lengths, lengths.length);
        var shortest = IntStream.range(0, lengths.length).boxed().sorted(Comparator.comparingInt(i -> lengths[i])).toList();
        for (int pos = 0; pos < shortest.size(); pos++) {
            int i = shortest.get(pos);
            int share = remaining / (shortest.size() - pos);
            caps[i] = Math.min(share, lengths[i]);
            remaining -= caps[i];
        }
        var result = new ArrayList<String>();
        for (int i = 0; i < labels.size(); i++) {
            String body = contents.get(i);
            String note = "…（本条共 " + lengths[i] + " 字）";
            if (caps[i] < lengths[i]) body = caps[i] < note.length() ? "" : Prompts.clip(body, caps[i] - note.length()) + note;
            result.add(labels.get(i) + body);
        }
        return String.join("\n\n", result);
    }

    private String label(MessageMapper.HistoryMessage hit) {
        String title = hit.title() == null || hit.title().isBlank() ? "未命名会话" : hit.title();
        String when = DATE.format(hit.createdAt().atZoneSameInstant(ZoneId.systemDefault()));
        return when + " · 《" + title + "》 · " + ("user".equals(hit.role()) ? "用户" : "助手") + "：\n";
    }

    private static ChatTools.Result outcome(String summary, String evidence) {
        return new ChatTools.Result(summary, evidence, false);
    }
}

package cn.kb.chat;

import cn.kb.common.HttpError;
import cn.kb.common.Settings;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.Map;
import java.util.UUID;
import org.springframework.stereotype.Service;

@Service
public class ChatUsage {
    private final ConversationMapper conversations;
    private final MessageMapper messages;
    private final ChatUsageMapper usage;
    private final Settings settings;
    private final ChatMemory memory;

    public ChatUsage(ConversationMapper conversations, MessageMapper messages, ChatUsageMapper usage,
                     Settings settings, ChatMemory memory) {
        this.conversations = conversations;
        this.messages = messages;
        this.usage = usage;
        this.settings = settings;
        this.memory = memory;
    }

    public record Tokens(long input, long output, long hit, long miss) {
        public static final Tokens EMPTY = new Tokens(0, 0, 0, 0);

        public static Tokens from(JsonNode usage) {
            long prompt = usage.path("prompt_tokens").asLong();
            long hit = usage.path("prompt_cache_hit_tokens").asLong();
            return new Tokens(prompt, usage.path("completion_tokens").asLong(), hit,
                usage.path("prompt_cache_miss_tokens").asLong(Math.max(0L, prompt - hit)));
        }

        public Map<String, Long> payload() {
            return Map.of("prompt_tokens", input, "completion_tokens", output, "total_tokens", input + output,
                "prompt_cache_hit_tokens", hit, "prompt_cache_miss_tokens", miss);
        }

        public Tokens plus(Tokens next) {
            return new Tokens(input + next.input, output + next.output, hit + next.hit, miss + next.miss);
        }

        Map<String, Object> cumulative() {
            long base = hit + miss == 0 ? input : hit + miss;
            return Map.of("input_tokens", input, "output_tokens", output, "cache_hit_tokens", hit,
                "cache_miss_tokens", miss, "cache_hit_ratio", base == 0 ? 0 : ratio(hit, base));
        }
    }

    Map<String, Object> snapshot(UUID id) {
        var context = conversations.snapshot(id).orElseThrow(() -> new HttpError(404, "会话不存在"));
        int used = estimate(context.summary()) + estimate(memory.render(id))
            + messages.retainedContent(id, context.upto()).stream().mapToInt(ChatUsage::estimate).sum();
        Tokens tokens = usage.find(id).orElse(Tokens.EMPTY);
        int threshold = Math.max(1, settings.contextHighWatermark());
        return Map.of("context", Map.of("used_tokens", used, "compaction_at_tokens", threshold,
            "hard_ceiling_tokens", settings.contextHardCeiling(), "remaining_tokens", Math.max(0, threshold - used),
            "ratio", ratio(used, threshold)), "cumulative", tokens.cumulative());
    }

    static int estimate(String text) {
        int ascii = (int) text.codePoints().filter(ch -> ch < 128).count();
        return (ascii + 3) / 4 + text.codePointCount(0, text.length()) - ascii;
    }

    private static double ratio(long value, long total) {
        // Python 的 round 对二进制浮点原值取舍，先乘再舍会改变临界点。
        return new java.math.BigDecimal((double) value / total)
            .setScale(4, java.math.RoundingMode.HALF_EVEN).doubleValue();
    }
}

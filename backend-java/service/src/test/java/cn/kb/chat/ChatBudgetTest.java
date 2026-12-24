package cn.kb.chat;

import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ChatBudgetTest {
    @Test
    void fitsTextWithTruncationNoteIncludedInBudget() {
        String text = "中文内容".repeat(10);
        assertEquals(text, ChatBudget.fitText(text, ChatUsage.estimate(text)));
        String fitted = ChatBudget.fitText(text, 20);
        assertTrue(fitted.endsWith(ChatBudget.TRUNCATION_NOTE));
        assertTrue(ChatUsage.estimate(fitted) <= 20);
        assertEquals("", ChatBudget.fitText(text, 0));
        assertEquals("", ChatBudget.fitText(text, ChatUsage.estimate(ChatBudget.TRUNCATION_NOTE) - 1));
    }

    @Test
    void truncationNeverSplitsCodePoint() {
        String text = "😀".repeat(40);
        String fitted = ChatBudget.fitText(text, 20);
        assertTrue(fitted.startsWith("😀"));
        assertTrue(fitted.endsWith(ChatBudget.TRUNCATION_NOTE));
        assertTrue(ChatUsage.estimate(fitted) <= 20);
    }

    @Test
    void remainingTokensOnlyCountsStringContents() {
        List<Map<String, Object>> messages = List.of(
            Map.of("role", "user", "content", "中文"),
            Map.of("role", "assistant", "content", java.util.Collections.emptyMap()));
        // 消息内容是 2 个中文字符（2 tok）+ 空 map 不计。
        assertEquals(100 - 2 - 3, ChatBudget.remainingTokens(messages, 100, 3));
    }
}

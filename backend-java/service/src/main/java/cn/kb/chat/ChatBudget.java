package cn.kb.chat;

import java.util.List;
import java.util.Map;

/** 工具正文预算：按消息正文估算剩余 token，截断说明也计入预算。 */
final class ChatBudget {
    static final String OMITTED = "上下文预算不足，工具正文未展示";
    static final String TRUNCATION_NOTE = "\n…（内容过长，已截断）";

    private ChatBudget() {}

    /** 为最终回答保留输出预算后，工具还能占用的 token。 */
    static int remainingTokens(List<Map<String, Object>> messages, int hardCeiling, int targetTokens) {
        int used = 0;
        for (var message : messages) {
            Object content = message.get("content");
            if (content instanceof String text) used += ChatUsage.estimate(text);
        }
        return hardCeiling - used - targetTokens;
    }

    static String fitText(String text, int budget) {
        if (budget <= 0) return "";
        if (ChatUsage.estimate(text) <= budget) return text;
        if (ChatUsage.estimate(TRUNCATION_NOTE) >= budget) return "";
        int total = text.codePointCount(0, text.length());
        int low = 0;
        int high = total;
        while (low < high) {
            int middle = (low + high + 1) / 2;
            if (ChatUsage.estimate(text.substring(0, text.offsetByCodePoints(0, middle)) + TRUNCATION_NOTE) <= budget) {
                low = middle;
            } else {
                high = middle - 1;
            }
        }
        return text.substring(0, text.offsetByCodePoints(0, low)) + TRUNCATION_NOTE;
    }
}

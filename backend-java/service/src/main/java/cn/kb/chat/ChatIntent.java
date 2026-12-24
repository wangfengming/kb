package cn.kb.chat;

import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.chat.ChatUsage.Tokens;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
final class ChatIntent {
    private static final Logger LOG = LoggerFactory.getLogger(ChatIntent.class);
    private static final Pattern GREETING = Pattern.compile(
        "^\\s*(你好|您好|hi|hello|hi there|嗨|在吗|谢谢|多谢|感谢|早上好|晚上好|再见)[\\s!！。.~～?？]*$",
        Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CHARACTER_CLASS);
    private static final java.util.Set<String> ROUTES = java.util.Set.of("chat", "kb", "web");
    private static final int HISTORY_CHARS = 600;
    private static final int SUMMARY_CHARS = 300;
    private static final int MAX_SUB_QUESTIONS = 3;
    private static final int MAX_SUB_QUESTION_CHARS = 120;
    private static final List<String> PLAN_MARKERS = List.of("[会话检查点", "[用户记忆", "[/用户记忆");
    private final ChatModel model;
    private final ObjectMapper json;
    private final Settings settings;
    private final String classifierModel;
    private final LangfuseTrace trace;

    ChatIntent(ChatModel model, ObjectMapper json, Settings settings, LangfuseTrace trace,
               @Value("${LLM_CLASSIFIER_MODEL:deepseek-flash}") String classifierModel) {
        this.model = model;
        this.json = json;
        this.settings = settings;
        this.classifierModel = classifierModel;
        this.trace = trace;
    }

    record Decision(String route, String reason, double confidence, String question, List<String> plan, boolean memoryCandidate, Tokens usage) {}

    boolean greeting(String message) {
        return GREETING.matcher(message).matches();
    }

    Decision rule(ChatInput input) {
        String question = input.message();
        if (greeting(question)) return rule("chat", "寒暄/致谢", question);
        boolean webAllowed = web(input);
        if (PublicWebClient.extract(question) != null) return webAllowed ? rule("web", "消息里给了链接", question)
            : rule("chat", "消息里给了链接，但联网未开启", question);
        if (!"force".equals(input.webMode())) return null;
        return webAllowed ? rule("web", "用户要求强制联网", question) : rule("chat", "未开启联网能力", question);
    }

    boolean web(ChatInput input) {
        return settings.webSearchEnabled() && !settings.deepseekApiKey().isBlank() && !"off".equals(input.webMode());
    }

    Decision classify(ChatInput input, List<Map<String, Object>> history, String summary) {
        Decision classified = classifyRaw(input.message(), history, summary);
        if (classified == null) return fallback(input.message());
        if (!"web".equals(classified.route()) || (web(input) && !settings.kbWebSearchEnabled())) return classified;
        String suffix = web(input) ? "；知识库优先，不足再联网" : "；联网未开启，改为知识库";
        return new Decision("kb", classified.reason() + suffix, classified.confidence(), classified.question(),
            classified.plan(), classified.memoryCandidate(), classified.usage());
    }

    Decision classifyRaw(String question, List<Map<String, Object>> history) {
        return classifyRaw(question, history, "");
    }

    Decision classifyRaw(String question, List<Map<String, Object>> history, String summary) {
        if (model.stub() || settings.deepseekApiKey().isBlank()) return null;
        try (var observation = trace.span("intent.classify")) {
            observation.input(Map.of("message", question, "history_size", history.size()));
            return classifyObserved(question, history, summary, observation);
        }
    }

    private Decision classifyObserved(String question, List<Map<String, Object>> history, String summary,
                                     LangfuseTrace.Observation observation) {
        try {
            List<Map<String, Object>> messages = new ArrayList<>();
            messages.add(message("system", Prompts.get("intent")));
            for (JsonNode example : json.readTree(Prompts.load("intent-examples.json"))) {
                messages.add(message("human".equals(example.get(0).asText()) ? "user" : "assistant",
                    example.get(1).asText()));
            }
            String prefix = "最近对话：\n" + historyText(history, summary) + "\n\n用户消息：";
            messages.add(message("user", prefix + question));
            var completion = model.complete(messages, 500, classifierModel, true, 15);
            var decision = decode(question, json.readTree(completion.content()), completion.usage());
            if (decision == null) throw new ChatModel.Failure("意图分类结果无效");
            observation.route(decision.route());
            observation.output(decision);
            return decision;
        } catch (Exception error) {
            observation.failure(error.getClass().getSimpleName());
            LOG.warn("意图分类失败 原因={}", error instanceof ChatModel.Failure ? error.getMessage() : error.getClass().getSimpleName());
            return null;
        }
    }

    Decision decode(String original, JsonNode result, Tokens usage) {
        String intent = result.path("intent").asText("");
        if (!ROUTES.contains(intent)) return null;
        JsonNode confidence = result.path("confidence");
        if (!confidence.isNumber() || confidence.asDouble() < 0 || confidence.asDouble() > 1) return null;
        if (!result.path("is_question").isBoolean() || !result.path("multi_hop").isBoolean()
            || !result.path("memory_candidate").isBoolean()) return null;
        String reason = Prompts.clip(result.path("reason").asText("分类失败，先查知识库"), 200);
        boolean isQuestion = result.path("is_question").asBoolean();
        String question = cleanStandalone(result.path("standalone_question").asText(""), original, isQuestion);
        List<String> plan = result.path("multi_hop").asBoolean() ? subQuestions(result.path("sub_questions")) : List.of();
        return new Decision(intent, reason, confidence.asDouble(), question, plan,
            result.path("memory_candidate").asBoolean(), usage);
    }

    static String cleanStandalone(String raw, String original, boolean isQuestion) {
        String text = raw.strip().replaceAll("^[\"'“”「」]+|[\"'“”「」]+$", "").strip();
        if (!isQuestion || text.isEmpty() || text.codePointCount(0, text.length()) > 200) return original;
        return text;
    }

    private static List<String> subQuestions(JsonNode items) {
        var cleaned = new ArrayList<String>();
        var seen = new java.util.HashSet<String>();
        if (items.isArray()) for (JsonNode item : items) {
            if (!item.isTextual()) continue;
            String text = item.asText().strip().replaceAll("^[\"'“”「」]+|[\"'“”「」]+$", "").strip();
            if (text.isEmpty()) continue;
            text = text.replaceAll("(?U)\\s+", " ");
            text = text.replace("<", "＜").replace(">", "＞");
            for (String marker : PLAN_MARKERS) text = text.replace(marker, marker.replace("[", "［"));
            text = Prompts.clip(text, MAX_SUB_QUESTION_CHARS);
            String key = text.replaceAll("(?U)\\s+", "");
            if (!seen.add(key)) continue;
            cleaned.add(text);
            if (cleaned.size() >= MAX_SUB_QUESTIONS) break;
        }
        return cleaned.size() < 2 ? List.of() : cleaned;
    }

    /** 分类器的历史：摘要补上被压缩掉的早期事实，system 行标成背景而不是助手发言。 */
    static String historyText(List<Map<String, Object>> history, String summary) {
        String text = formatHistory(history, HISTORY_CHARS);
        if (summary == null || summary.isBlank()) return text;
        return "历史摘要：" + Prompts.clip(summary, SUMMARY_CHARS) + "\n" + text;
    }

    static String formatHistory(List<Map<String, Object>> history, int maxChars) {
        var lines = new ArrayList<String>();
        int used = 0;
        for (int i = history.size() - 1; i >= 0; i--) {
            var row = history.get(i);
            String role = "user".equals(row.get("role")) ? "用户" : "assistant".equals(row.get("role")) ? "助手" : "背景";
            Object content = row.get("content");
            String line = role + "：" + Prompts.clip(content == null ? "" : content.toString(), 600);
            if (!lines.isEmpty() && used + line.length() > maxChars) break;
            lines.add(line);
            used += line.length();
        }
        java.util.Collections.reverse(lines);
        return String.join("\n", lines);
    }

    /** 记忆抽取只带最近 3 条用户发言；助手回答可能含文档内容，不能进记忆。 */
    static String formatUserContext(List<Map<String, Object>> history) {
        var lines = new ArrayList<String>();
        for (int i = history.size() - 1; i >= 0 && lines.size() < 3; i--) {
            var row = history.get(i);
            if (!"user".equals(row.get("role"))) continue;
            Object content = row.get("content");
            lines.add(Prompts.clip(content == null ? "" : content.toString(), 300));
        }
        if (lines.isEmpty()) return "（无）";
        java.util.Collections.reverse(lines);
        return String.join("\n", lines.stream().map(line -> "- " + line).toList());
    }

    static Map<String, Object> message(String role, String content) {
        return Map.of("role", role, "content", content);
    }

    private static Decision fallback(String question) {
        return new Decision("kb", "分类失败，先查知识库", 0.3, question, List.of(), false, Tokens.EMPTY);
    }

    private static Decision rule(String route, String reason, String question) {
        return new Decision(route, reason, 1, question, List.of(), false, Tokens.EMPTY);
    }
}

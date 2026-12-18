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

    Decision classify(ChatInput input, List<Map<String, Object>> history) {
        Decision classified = classifyRaw(input.message(), history);
        if (classified == null) return fallback(input.message());
        if (!"web".equals(classified.route()) || (web(input) && !settings.kbWebSearchEnabled())) return classified;
        String suffix = web(input) ? "；知识库优先，不足再联网" : "；联网未开启，改为知识库";
        return new Decision("kb", classified.reason() + suffix, classified.confidence(), classified.question(),
            classified.plan(), classified.memoryCandidate(), classified.usage());
    }

    Decision classifyRaw(String question, List<Map<String, Object>> history) {
        if (model.stub() || settings.deepseekApiKey().isBlank()) return null;
        try (var observation = trace.span("intent.classify")) {
            observation.input(Map.of("message", question, "history_size", history.size()));
            return classifyObserved(question, history, observation);
        }
    }

    private Decision classifyObserved(String question, List<Map<String, Object>> history,
                                     LangfuseTrace.Observation observation) {
        try {
            List<Map<String, Object>> messages = new ArrayList<>();
            messages.add(message("system", Prompts.get("intent")));
            for (JsonNode example : json.readTree(Prompts.load("intent-examples.json"))) {
                messages.add(message("human".equals(example.get(0).asText()) ? "user" : "assistant",
                    example.get(1).asText()));
            }
            String prefix = "最近对话：\n" + stringifyHistory(history) + "\n\n用户消息：";
            messages.add(message("user", prefix + question));
            var completion = model.complete(messages, 500, classifierModel, true, 15);
            var decision = decode(question, json.readTree(completion.content()), completion.usage());
            observation.route(decision.route());
            observation.output(decision);
            return decision;
        } catch (Exception error) {
            observation.failure(error.getClass().getSimpleName());
            LOG.warn("意图分类失败 原因={}", error instanceof ChatModel.Failure ? error.getMessage() : error.getClass().getSimpleName());
            return null;
        }
    }

    private Decision decode(String original, JsonNode result, Tokens usage) {
        String intent = result.path("intent").asText("kb");
        String reason = Prompts.clip(result.path("reason").asText("分类失败，先查知识库"), 200);
        String rewritten = result.path("standalone_question").asText().strip();
        String question = result.path("is_question").asBoolean() && !rewritten.isBlank()
            && rewritten.codePointCount(0, rewritten.length()) <= 200 ? rewritten : original;
        List<String> plan = new ArrayList<>();
        if (result.path("multi_hop").asBoolean()) result.path("sub_questions").forEach(item -> {
            if (plan.size() < 4 && item.isTextual() && !item.asText().isBlank()) plan.add(Prompts.clip(item.asText(), 200));
        });
        return new Decision(intent, reason, result.path("confidence").asDouble(0.3), question,
            plan.size() < 2 ? List.of() : plan, result.path("memory_candidate").asBoolean(), usage);
    }

    static String stringifyHistory(List<Map<String, Object>> history) {
        var text = new StringBuilder();
        for (int i = history.size() - 1; i >= 0 && text.length() < 4000; i--) {
            var row = history.get(i);
            String role = "user".equals(row.get("role")) ? "用户" : "助手";
            text.insert(0, role + "：" + Prompts.clip((String) row.get("content"), 600) + "\n");
        }
        return text.toString();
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

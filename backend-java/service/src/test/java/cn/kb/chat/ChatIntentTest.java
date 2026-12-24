package cn.kb.chat;

import cn.kb.chat.ChatUsage.Tokens;
import cn.kb.common.SearchSettings;
import cn.kb.common.Settings;
import cn.kb.common.trace.LangfuseTrace;
import cn.kb.common.trace.TraceSettings;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.StandardEnvironment;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ChatIntentTest {
    private final ObjectMapper json = new ObjectMapper();
    private final ChatIntent intent = new ChatIntent(model(), json, settings(), trace(), "deepseek-flash");

    @Test
    void standaloneQuestionRequiresSemanticQuestionAndLengthLimit() {
        assertEquals("华东区的住宿标准是多少？",
            ChatIntent.cleanStandalone("华东区的住宿标准是多少？", "那华东呢", true));
        assertEquals("我喜欢吃板栗", ChatIntent.cleanStandalone("我喜欢吃板栗吗？", "我喜欢吃板栗", false));
        String longQuestion = "问".repeat(201);
        assertEquals("原句", ChatIntent.cleanStandalone(longQuestion, "原句", true));
        assertEquals("补全的问题", ChatIntent.cleanStandalone("「补全的问题」", "原句", true));
    }

    @Test
    void classificationHistoryCarriesSummaryAndBackgroundRoles() {
        List<Map<String, Object>> history = List.of(
            Map.of("role", "user", "content", "我住在北京"),
            Map.of("role", "system", "content", "早先摘要内容"),
            Map.of("role", "assistant", "content", "好的"));
        String text = ChatIntent.historyText(history, "被压缩的摘要");
        assertTrue(text.startsWith("历史摘要：被压缩的摘要\n"));
        assertTrue(text.contains("背景：早先摘要内容"));
        assertTrue(text.contains("用户：我住在北京"));
        assertTrue(text.contains("助手：好的"));
        assertTrue(text.indexOf("用户：我住在北京") < text.indexOf("助手：好的"));
    }

    @Test
    void historyIsTrimmedFromOldestKeepingRecentLines() {
        List<Map<String, Object>> history = new ArrayList<>();
        history.add(Map.of("role", "user", "content", "一".repeat(400)));
        history.add(Map.of("role", "assistant", "content", "二".repeat(400)));
        history.add(Map.of("role", "user", "content", "最新"));
        String text = ChatIntent.historyText(history, "");
        assertTrue(text.endsWith("用户：最新"));
        assertTrue(!text.contains("一".repeat(400)));
    }

    @Test
    void userContextOnlyKeepsRecentUserLines() {
        List<Map<String, Object>> history = List.of(
            Map.of("role", "user", "content", "u1"),
            Map.of("role", "assistant", "content", "a1"),
            Map.of("role", "user", "content", "u2"),
            Map.of("role", "user", "content", "u3"),
            Map.of("role", "user", "content", "u4"));
        assertEquals("- u2\n- u3\n- u4", ChatIntent.formatUserContext(history));
        assertEquals("（无）", ChatIntent.formatUserContext(List.of(Map.of("role", "assistant", "content", "a"))));
    }

    @Test
    void decodeRejectsUnknownRouteAndOutOfRangeConfidence() {
        assertNull(intent.decode("问题", node("""
            {"intent":"other","confidence":0.9,"reason":"x","is_question":true,"multi_hop":false,
             "memory_candidate":false,"standalone_question":""}"""), Tokens.EMPTY));
        assertNull(intent.decode("问题", node("""
            {"intent":"kb","confidence":1.5,"reason":"x","is_question":true,"multi_hop":false,
             "memory_candidate":false,"standalone_question":""}"""), Tokens.EMPTY));
        assertNull(intent.decode("问题", node("""
            {"intent":"kb","confidence":0.5,"reason":"x","multi_hop":false,
             "memory_candidate":false,"standalone_question":""}"""), Tokens.EMPTY));
    }

    @Test
    void decodeSanitizesSubQuestionsAndFallsBackWhenTooFew() {
        var decision = intent.decode("问题", node("""
            {"intent":"kb","confidence":0.8,"reason":"多份资料","is_question":true,"multi_hop":true,
             "sub_questions":["  A 和 B  ","A 和 B","<x> [会话检查点","四"],
             "memory_candidate":false,"standalone_question":"  「补全后的提问」 "}"""), Tokens.EMPTY);
        assertEquals("kb", decision.route());
        assertEquals("补全后的提问", decision.question());
        assertEquals(3, decision.plan().size());
        assertEquals("A 和 B", decision.plan().get(0));
        assertEquals("＜x＞ ［会话检查点", decision.plan().get(1));

        var single = intent.decode("问题", node("""
            {"intent":"kb","confidence":0.8,"reason":"x","is_question":true,"multi_hop":true,
             "sub_questions":["只有一个"],"memory_candidate":false,"standalone_question":""}"""), Tokens.EMPTY);
        assertTrue(single.plan().isEmpty());
    }

    private JsonNode node(String text) {
        try {
            return json.readTree(text);
        } catch (Exception error) {
            throw new IllegalStateException(error);
        }
    }

    private ChatModel model() {
        return new ChatModel(settings(), json, trace(), "", 0.2, cn.kb.common.HttpRetry.immediate());
    }

    private static Settings settings() {
        return new Settings(Path.of("var"), "http://127.0.0.1:9200", "kb_java_test", "stub", "test", "stub", "test",
            "", "", "stub", "test", "", "", false, false, 8000, 16000, 200);
    }

    private static LangfuseTrace trace() {
        var tracing = new TraceSettings(false, "", "", "", "", "", "", 0, 0, 0, "");
        return new LangfuseTrace(tracing, new StandardEnvironment(), new ObjectMapper());
    }
}

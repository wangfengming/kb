package cn.kb.chat;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class ChatModelTest {
    private static final String TOKEN = "data: {\"choices\":[{\"delta\":{\"content\":\"正文\"}}]}";
    private final ObjectMapper json = new ObjectMapper();
    private final StringBuilder text = new StringBuilder();
    private final ChatModel.StreamSink sink = new ChatModel.StreamSink() {
        public void write(String token) { text.append(token); }
        public void reasoning(String token) {}
        public void discard() { text.setLength(0); }
    };

    @Test
    void returnsCompleteAnswerAndUsage() throws IOException {
        var answer = ChatModel.parseStream(json, List.of(TOKEN, "data: {\"choices\":[{\"finish_reason\":\"stop\"}]}",
            "data: {\"usage\":{\"prompt_tokens\":7,\"completion_tokens\":2}}", "data: [DONE]").iterator(), sink);
        assertEquals("正文", text.toString());
        assertEquals(7, answer.usage().input());
        assertEquals(2, answer.usage().output());
    }

    @Test
    void rejectsUnexpectedEofAfterToken() {
        var failure = assertThrows(ChatModel.Failure.class,
            () -> ChatModel.parseStream(json, List.of(TOKEN).iterator(), sink));
        assertEquals("模型流在完成前断开", failure.getMessage());
    }

    @Test
    void distinguishesMalformedProviderFrameFromClientDisconnect() {
        var failure = assertThrows(ChatModel.Failure.class,
            () -> ChatModel.parseStream(json, List.of(TOKEN, "data: {\"choices\":").iterator(), sink));
        assertEquals("模型返回了无法读取的流式数据", failure.getMessage());
    }

    @ParameterizedTest
    @ValueSource(strings = {"length", "content_filter"})
    void rejectsTruncatedOrFilteredAnswer(String reason) {
        String terminal = "data: {\"choices\":[{\"finish_reason\":\"" + reason + "\"}]}";
        assertThrows(ChatModel.Failure.class,
            () -> ChatModel.parseStream(json, List.of(TOKEN, terminal, "data: [DONE]").iterator(), sink));
    }
}
